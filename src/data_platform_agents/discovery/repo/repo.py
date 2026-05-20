"""High-level engagement-repo API.

:class:`EngagementRepo` is what sub-agents and the workflow actually call. It
hides the per-artifact serdes, enforces the canonical on-disk layout, and
routes every write through the :class:`WriteLog` so the reproducibility trail
is non-optional.

Layout under ``<engagement-root>/`` (matches the template at
``templates/engagement/``)::

    00-intake/
      questionnaire-template.md              ← seeded by the scaffolder
      responses/<date>-<slug>.md             ← client-filled responses
    02-requirements/
      requirements-catalog.yaml              ← structured catalog (this serde)
      requirements-catalog.md                ← rendered view (not in this PR)
    03-decisions/
      records/<id>-<slug>.md                 ← one file per ADR
    05-signoffs/
      <signoff-id>.md                        ← one file per phase pack
    .engagement/
      writes.jsonl                           ← write log
"""

from __future__ import annotations

import re
from pathlib import Path

from ..guards import WriteMetadataPolicy
from ..references import (
    ReferenceManifestEntry,
    detect_content_type,
    read_sidecar,
    readers,
    sidecar_path,
    write_sidecar,
)
from ..schemas import (
    DecisionRecord,
    QuestionnaireResponse,
    RequirementsCatalog,
    SignOffPack,
)
from . import _serde_catalog, _serde_decision, _serde_questionnaire, _serde_signoff
from .writelog import ArtifactType, WriteEntry, WriteLog, now_utc

# ---- on-disk layout constants -------------------------------------------

CATALOG_RELPATH = Path("02-requirements") / "requirements-catalog.yaml"
DECISIONS_DIR = Path("03-decisions") / "records"
SIGNOFFS_DIR = Path("05-signoffs")
QUESTIONNAIRE_DIR = Path("00-intake") / "responses"
REFERENCES_DIR = Path("06-references")


def _slugify(text: str) -> str:
    """Filesystem-friendly slug from a title. Lowercase, alphanumerics + hyphens."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:60] if slug else "untitled"


class EngagementRepoError(ValueError):
    """Raised for layout-level problems — missing files, ambiguous IDs."""


class EngagementRepo:
    """Read/write the four engagement artifact types in a single repo.

    Pass ``write_policy=WriteMetadataPolicy()`` to require every write to
    declare ``prompt_version``, ``model``, and ``input_hashes``. Sub-agents
    in production should always wire this in; tests usually don't.
    """

    def __init__(
        self,
        root: Path | str,
        *,
        write_policy: WriteMetadataPolicy | None = None,
    ) -> None:
        self.root = Path(root).resolve()
        if not self.root.exists():
            raise EngagementRepoError(f"Repo root does not exist: {self.root}")
        self.writelog = WriteLog(self.root)
        self._write_policy = write_policy

    # ---- paths ----------------------------------------------------------

    def catalog_path(self) -> Path:
        return self.root / CATALOG_RELPATH

    def _find_decision_file(self, decision_id: str) -> Path | None:
        """Locate an existing decision file by ID. Returns None if not found.

        Raises if multiple files match the same ID (filesystem invariant
        violation — the agent should never produce this state).
        """
        directory = self.root / DECISIONS_DIR
        if not directory.exists():
            return None
        matches = list(directory.glob(f"{decision_id}-*.md"))
        if not matches:
            return None
        if len(matches) > 1:
            raise EngagementRepoError(
                f"Multiple files for {decision_id}: {[m.name for m in matches]}"
            )
        return matches[0]

    def decision_path(self, decision_id: str, title: str | None = None) -> Path:
        """Return the file path for a decision ID.

        If a file already exists for the ID, returns it. Otherwise computes
        the path that would be used for a new decision with this ID — ``title``
        is required to compute the slug.
        """
        existing = self._find_decision_file(decision_id)
        if existing is not None:
            return existing
        if title is None:
            raise EngagementRepoError(
                f"No existing file for {decision_id} and no title given to create one"
            )
        return self.root / DECISIONS_DIR / f"{decision_id}-{_slugify(title)}.md"

    def signoff_path(self, signoff_id: str) -> Path:
        return self.root / SIGNOFFS_DIR / f"{signoff_id}.md"

    def questionnaire_path(self, name: str) -> Path:
        if not name.endswith(".md"):
            name = name + ".md"
        return self.root / QUESTIONNAIRE_DIR / name

    # ---- reads ----------------------------------------------------------

    def read_catalog(self) -> RequirementsCatalog:
        path = self.catalog_path()
        if not path.exists():
            raise EngagementRepoError(f"Catalog not found at {path}")
        return _serde_catalog.load_file(path)

    def read_decision(self, decision_id: str) -> tuple[DecisionRecord, str]:
        path = self._find_decision_file(decision_id)
        if path is None:
            raise EngagementRepoError(f"Decision {decision_id} not found")
        return _serde_decision.load_file(path)

    def read_signoff(self, signoff_id: str) -> tuple[SignOffPack, str]:
        path = self.signoff_path(signoff_id)
        if not path.exists():
            raise EngagementRepoError(f"Sign-off {signoff_id} not found at {path}")
        return _serde_signoff.load_file(path)

    def read_questionnaire(self, name: str) -> tuple[QuestionnaireResponse, str]:
        path = self.questionnaire_path(name)
        if not path.exists():
            raise EngagementRepoError(f"Questionnaire response not found at {path}")
        return _serde_questionnaire.load_file(path)

    # ---- iteration ------------------------------------------------------

    def list_decisions(self) -> list[DecisionRecord]:
        """All decisions in the repo, sorted by ID."""
        directory = self.root / DECISIONS_DIR
        if not directory.exists():
            return []
        records: list[DecisionRecord] = []
        for path in sorted(directory.glob("*.md")):
            record, _ = _serde_decision.load_file(path)
            records.append(record)
        return sorted(records, key=lambda r: r.id)

    def list_signoffs(self) -> list[SignOffPack]:
        directory = self.root / SIGNOFFS_DIR
        if not directory.exists():
            return []
        packs: list[SignOffPack] = []
        for path in sorted(directory.glob("*.md")):
            pack, _ = _serde_signoff.load_file(path)
            packs.append(pack)
        return packs

    # ---- reference documents (#55781) ----------------------------------

    def references_dir(self) -> Path:
        return self.root / REFERENCES_DIR

    def list_references(self) -> list[ReferenceManifestEntry]:
        """All reference docs with sidecar manifests, sorted by id.

        Docs without a sidecar are ignored — the extractor sub-agent only
        sees properly catalogued references, never raw drops.
        """
        directory = self.references_dir()
        if not directory.exists():
            return []
        entries: list[ReferenceManifestEntry] = []
        for sidecar in sorted(directory.glob("*.meta.yaml")):
            # The doc file is the sidecar minus '.meta.yaml'
            doc_path = sidecar.with_name(sidecar.name[: -len(".meta.yaml")])
            if not doc_path.exists():
                continue  # orphan sidecar; skip
            entries.append(read_sidecar(doc_path))
        return entries

    def _find_reference_path(self, doc_id: str) -> Path:
        directory = self.references_dir()
        if directory.exists():
            # Doc_id is the filename stem; match against any supported extension.
            for sidecar in directory.glob(f"{doc_id}.*.meta.yaml"):
                doc_path = sidecar.with_name(sidecar.name[: -len(".meta.yaml")])
                if doc_path.exists():
                    return doc_path
        raise EngagementRepoError(f"Reference {doc_id!r} not found")

    def read_reference(self, doc_id: str) -> str:
        """Return the extracted text for ``doc_id``.

        The agent gets plain text — the original binary lives on disk; this
        method does not return it. PDFs come back with ``## Page N`` markers
        so :class:`ReferenceCitation.section` can name pages.
        """
        doc_path = self._find_reference_path(doc_id)
        entry = read_sidecar(doc_path)
        return readers.read(doc_path, entry.content_type)

    def add_reference(
        self,
        source_file: Path | str,
        *,
        title: str,
        description: str,
        added_by: str,
        source: str | None = None,
        classification: str | None = None,
    ) -> ReferenceManifestEntry:
        """Copy a file into 06-references/ and write its manifest sidecar.

        ``doc_id`` is the filename stem (e.g. 'data-dictionary-v3.docx' →
        'data-dictionary-v3'). Returns the manifest entry that was written.
        """
        import hashlib
        import shutil

        src = Path(source_file)
        if not src.exists():
            raise EngagementRepoError(f"Reference file not found: {src}")
        content_type = detect_content_type(src)
        doc_id = src.stem

        directory = self.references_dir()
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / src.name
        if target.exists():
            raise EngagementRepoError(
                f"Reference {target.name} already exists. "
                f"Use a different filename or remove the existing entry first."
            )
        shutil.copy2(src, target)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()

        entry = ReferenceManifestEntry(
            id=doc_id,
            title=title,
            description=description,
            content_type=content_type,
            classification=classification,
            hash_sha256=digest,
            added_at=now_utc(),
            added_by=added_by,
            source=source,
        )
        write_sidecar(target, entry)
        return entry

    # ---- writes (routed through the write log) --------------------------

    def write_catalog(
        self,
        catalog: RequirementsCatalog,
        *,
        writer: str,
        prompt_version: str | None = None,
        model: str | None = None,
        input_hashes: list[str] | None = None,
        note: str | None = None,
    ) -> Path:
        self._check_policy(
            writer=writer, prompt_version=prompt_version,
            model=model, input_hashes=input_hashes,
        )
        path = self.catalog_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        _serde_catalog.dump_file(path, catalog)
        self._log_write(
            "catalog", path, writer, prompt_version, model, input_hashes, note
        )
        return path

    def write_decision(
        self,
        decision: DecisionRecord,
        body: str = "",
        *,
        writer: str,
        prompt_version: str | None = None,
        model: str | None = None,
        input_hashes: list[str] | None = None,
        note: str | None = None,
    ) -> Path:
        self._check_policy(
            writer=writer, prompt_version=prompt_version,
            model=model, input_hashes=input_hashes,
        )
        path = self.decision_path(decision.id, title=decision.title)
        path.parent.mkdir(parents=True, exist_ok=True)
        _serde_decision.dump_file(path, decision, body)
        self._log_write(
            "decision", path, writer, prompt_version, model, input_hashes, note
        )
        return path

    def write_signoff(
        self,
        pack: SignOffPack,
        body: str = "",
        *,
        writer: str,
        prompt_version: str | None = None,
        model: str | None = None,
        input_hashes: list[str] | None = None,
        note: str | None = None,
    ) -> Path:
        self._check_policy(
            writer=writer, prompt_version=prompt_version,
            model=model, input_hashes=input_hashes,
        )
        path = self.signoff_path(pack.signoff_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        _serde_signoff.dump_file(path, pack, body)
        self._log_write(
            "signoff", path, writer, prompt_version, model, input_hashes, note
        )
        return path

    def write_questionnaire(
        self,
        response: QuestionnaireResponse,
        name: str,
        body: str = "",
        *,
        writer: str,
        prompt_version: str | None = None,
        model: str | None = None,
        input_hashes: list[str] | None = None,
        note: str | None = None,
    ) -> Path:
        self._check_policy(
            writer=writer, prompt_version=prompt_version,
            model=model, input_hashes=input_hashes,
        )
        path = self.questionnaire_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        _serde_questionnaire.dump_file(path, response, body)
        self._log_write(
            "questionnaire", path, writer, prompt_version, model, input_hashes, note
        )
        return path

    # ---- internal -------------------------------------------------------

    def _check_policy(
        self,
        *,
        writer: str,
        prompt_version: str | None,
        model: str | None,
        input_hashes: list[str] | None,
    ) -> None:
        """Run the WriteMetadataPolicy (if configured) before touching disk.

        Raises GuardViolation if metadata is missing; the file is not written
        and the log is not updated.
        """
        if self._write_policy is not None:
            self._write_policy.check(
                writer=writer,
                prompt_version=prompt_version,
                model=model,
                input_hashes=input_hashes,
            )

    def _log_write(
        self,
        artifact_type: ArtifactType,
        absolute_path: Path,
        writer: str,
        prompt_version: str | None,
        model: str | None,
        input_hashes: list[str] | None,
        note: str | None,
    ) -> None:
        entry = WriteEntry(
            timestamp=now_utc(),
            artifact_type=artifact_type,
            artifact_path=str(absolute_path.relative_to(self.root)),
            writer=writer,
            prompt_version=prompt_version,
            model=model,
            input_hashes=input_hashes or [],
            note=note,
        )
        self.writelog.append(entry)
