"""CLI for the Data Platform Agents.

Usage:
    dp-agents new-table --mapping-file design/mapping/gold/dimension/D_Contact.MD
    dp-agents fix-bug --ticket-id 12345 --error "Column not found"
    dp-agents create-plugin --name dedupe_by_date --type stage
    dp-agents process-ticket 55670 --table d_contact --layer gold
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import structlog

# Load .env (silently no-op if file missing or python-dotenv not installed)
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from .core.runtime import AgentRuntime
from .build.workflows import (
    BugFixWorkflow,
    EndToEndTableWorkflow,
    NewTableWorkflow,
    PluginDevelopmentWorkflow,
)

# Configure structured logging
structlog.configure(
    processors=[
        structlog.stdlib.filter_by_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        structlog.dev.ConsoleRenderer(colors=True),
    ],
    wrapper_class=structlog.stdlib.BoundLogger,
    context_class=dict,
    logger_factory=structlog.stdlib.LoggerFactory(),
    cache_logger_on_first_use=True,
)

logger = structlog.get_logger()


def create_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="dp-agents",
        description="Data Platform Agent System",
    )
    parser.add_argument(
        "--config",
        type=str,
        help="Path to configuration file",
        default="config/settings.yaml",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Enable verbose output",
    )

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # New table command
    new_table_parser = subparsers.add_parser(
        "new-table",
        help="Implement a new table from mapping file",
    )
    new_table_parser.add_argument(
        "--mapping-file", "-m",
        type=str,
        required=True,
        help="Path to the mapping MD file",
    )
    new_table_parser.add_argument(
        "--ticket-id", "-t",
        type=str,
        help="ADO ticket ID",
    )
    new_table_parser.add_argument(
        "--output", "-o",
        type=str,
        help="Output path for generated YAML",
    )
    new_table_parser.add_argument(
        "--require-review",
        action="store_true",
        help="Require architect review",
    )
    new_table_parser.add_argument(
        "--validation-level",
        choices=["syntax_only", "schema", "full"],
        default="schema",
        help="Validation depth",
    )

    # Bug fix command
    fix_parser = subparsers.add_parser(
        "fix-bug",
        help="Analyze and fix a pipeline failure",
    )
    fix_parser.add_argument(
        "--ticket-id", "-t",
        type=str,
        help="ADO ticket ID",
    )
    fix_parser.add_argument(
        "--error", "-e",
        type=str,
        help="Error message",
    )
    fix_parser.add_argument(
        "--yaml-path", "-y",
        type=str,
        help="Path to the YAML config",
    )
    fix_parser.add_argument(
        "--notebook-run-id", "-n",
        type=str,
        help="Notebook run ID (for notebook failures)",
    )
    fix_parser.add_argument(
        "--description", "-d",
        type=str,
        help="Description of the bug",
    )

    # Plugin development command
    plugin_parser = subparsers.add_parser(
        "create-plugin",
        help="Create a new delta-gen plugin",
    )
    plugin_parser.add_argument(
        "--name", "-n",
        type=str,
        required=True,
        help="Plugin name",
    )
    plugin_parser.add_argument(
        "--type",
        choices=["column", "stage"],
        default="stage",
        help="Plugin type",
    )
    plugin_parser.add_argument(
        "--requirements", "-r",
        type=str,
        help="Plugin requirements",
    )
    plugin_parser.add_argument(
        "--ticket-id", "-t",
        type=str,
        help="ADO ticket ID",
    )
    plugin_parser.add_argument(
        "--output", "-o",
        type=str,
        help="Output path for plugin code",
    )
    plugin_parser.add_argument(
        "--skip-review",
        action="store_true",
        help="Skip architect review",
    )

    # Interactive mode
    interactive_parser = subparsers.add_parser(
        "interactive",
        help="Start interactive mode",
    )

    # Process-ticket: end-to-end workflow against a real ADO ticket (#55670).
    # Manual counterpart to the Foundry webhook entry-point — same dispatch,
    # no Foundry roundtrip. Useful for local trial + debugging.
    pt_parser = subparsers.add_parser(
        "process-ticket",
        help="Run EndToEndTableWorkflow against an ADO ticket (manual trigger)",
    )
    pt_parser.add_argument(
        "ticket_id",
        type=str,
        help="ADO work item ID (numeric)",
    )
    pt_parser.add_argument(
        "--table", "-T",
        dest="table_name",
        type=str,
        required=True,
        help="Target table name (e.g. d_contact)",
    )
    pt_parser.add_argument(
        "--layer", "-L",
        choices=["silver", "gold"],
        required=True,
        help="Medallion layer the table lives in",
    )
    pt_parser.add_argument(
        "--repo-path",
        type=str,
        default=None,
        help="Path to the data-platform repo on disk (default: $REPO_PATH)",
    )
    pt_parser.add_argument(
        "--run-files",
        type=str,
        nargs="*",
        default=None,
        help="Optional list of YAML filenames to scope the orchestrator run",
    )
    pt_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve inputs and exit without invoking the workflow",
    )
    pt_parser.add_argument(
        "--from-yaml",
        dest="from_yaml",
        type=str,
        default=None,
        metavar="PATH",
        help="Run from an existing delta-gen YAML instead of generating "
             "one from a mapping doc. Skips MappingParser + ConfigGenerator "
             "+ PipelineValidator + expression lint. Routing, upload, "
             "Executor, Observer, verify_table_built still run. Use for "
             "verification runs and table rebuilds.",
    )
    pt_parser.add_argument(
        "--skip-pr",
        dest="skip_pr",
        action="store_true",
        help="Skip ADOIntegrator open_pr. The run still uploads and "
             "executes against the target workspace; only the PR-creation "
             "step is suppressed. Required for verification runs so they "
             "don't open real PRs against main.",
    )
    pt_parser.add_argument(
        "--no-external-writes",
        action="store_true",
        help="Suppress PRs, ADO comments, diagnostic work items and state "
             "changes. Fabric execution is still allowed.",
    )
    pt_parser.add_argument(
        "--agent-framework-mapping-slice",
        action="store_true",
        help="Run MappingParser -> ConfigGenerator -> PipelineValidator through "
             "Microsoft Agent Framework. Explicit opt-in while migration gates "
             "are being proven; the remaining workflow stays unchanged.",
    )
    pt_parser.add_argument(
        "--agent-framework-checkpoint-dir",
        type=str,
        default=None,
        help="Durable directory for Agent Framework checkpoints. In Container "
             "Apps this should be a mounted persistent volume.",
    )
    pt_parser.add_argument(
        "--agent-framework-resume-checkpoint",
        type=str,
        default=None,
        help="Resume the opt-in mapping slice from a saved checkpoint ID.",
    )

    # Discovery agent — pre-build engagement intake (#55674 epic).
    # Subcommands live under `dp-agents discovery <subcommand>`.
    discovery_parser = subparsers.add_parser(
        "discovery",
        help="Discovery agent: pre-build engagement intake",
    )
    discovery_sub = discovery_parser.add_subparsers(
        dest="discovery_command", help="Discovery subcommands"
    )

    init_parser = discovery_sub.add_parser(
        "init",
        help="Scaffold a new engagement repo from the templates",
    )
    init_parser.add_argument(
        "--client", required=True, help="Client name (e.g. 'Acme Corp')"
    )
    init_parser.add_argument(
        "--project", required=True, help="Project name within the client"
    )
    init_parser.add_argument(
        "--target-dir",
        required=True,
        help="Where to scaffold the engagement (must be empty / not exist)",
    )
    init_parser.add_argument(
        "--start-date",
        help="Engagement start date YYYY-MM-DD (default: today)",
    )
    init_parser.add_argument(
        "--ado-org",
        help="(optional) ADO org for the printed push command",
    )
    init_parser.add_argument(
        "--ado-project",
        help="(optional) ADO project for the printed push command",
    )
    init_parser.add_argument(
        "--ado-repo",
        help="(optional) ADO repo name; defaults to '<client>-<project>' slugified",
    )
    init_parser.add_argument(
        "--no-git",
        action="store_true",
        help="Skip git init + first commit (for use in test harnesses)",
    )

    # dp-agents discovery add-reference (#55781)
    ref_parser = discovery_sub.add_parser(
        "add-reference",
        help="Add a reference doc (data dictionary, ERD, etc.) to an engagement",
    )
    ref_parser.add_argument(
        "--engagement",
        required=True,
        help="Engagement repo root (the directory scaffolded by `discovery init`)",
    )
    ref_parser.add_argument(
        "--file", required=True, help="Path to the reference doc to add"
    )
    ref_parser.add_argument(
        "--title", required=True, help="Short human-readable title"
    )
    ref_parser.add_argument(
        "--description",
        required=True,
        help="1-2 sentences describing what's in the doc (the extractor reads this)",
    )
    ref_parser.add_argument(
        "--added-by",
        default="dp-agents (CLI)",
        help="Who added it (consultant name + org)",
    )
    ref_parser.add_argument(
        "--source",
        help="Where the doc came from (e.g. 'Lisa via email 2026-05-22')",
    )
    ref_parser.add_argument(
        "--classification",
        choices=["public", "internal", "confidential", "restricted"],
        help="Data classification (default: none)",
    )

    # Synthetics suite — generate synthetic engagement fixtures.
    # Subcommands live under `dp-agents synth <subcommand>`. LLM-free.
    synth_parser = subparsers.add_parser(
        "synth",
        help="Synthetics: generate a synthetic engagement fixture end to end",
    )
    synth_sub = synth_parser.add_subparsers(
        dest="synth_command", help="Synthetics subcommands"
    )

    sb_parser = synth_sub.add_parser(
        "brief",
        help="Interactive wizard: ask/revise/confirm a scenario brief",
    )
    sb_parser.add_argument(
        "--out", required=True, help="Where to write the brief YAML"
    )

    sg_parser = synth_sub.add_parser(
        "generate",
        help="Generate + verify a fixture from a scenario brief",
    )
    sg_parser.add_argument(
        "--brief", required=True, help="Path to the scenario brief YAML"
    )
    sg_parser.add_argument(
        "--out",
        required=True,
        help="Output engagement dir (e.g. examples/engagements/<name>)",
    )

    return parser


async def run_new_table(args: argparse.Namespace, runtime: AgentRuntime) -> int:
    """Run the new table workflow."""
    logger.info("starting_new_table_workflow", mapping_file=args.mapping_file)

    workflow = NewTableWorkflow(runtime)
    result = await workflow.execute(
        request=f"Implement table from mapping: {args.mapping_file}",
        ticket_id=args.ticket_id,
        mapping_file=args.mapping_file,
        require_architect_review=args.require_review,
        validation_level=args.validation_level,
        output_path=args.output,
    )

    print("\n" + "=" * 60)
    print("WORKFLOW RESULT")
    print("=" * 60)
    print(f"Status: {result.status.value}")
    print(f"Duration: {result.total_duration_ms}ms")

    if result.success:
        print("\nArtifacts created:")
        for key, value in result.artifacts.items():
            if isinstance(value, str) and len(value) < 100:
                print(f"  - {key}: {value}")
            else:
                print(f"  - {key}")

        if args.output:
            print(f"\nYAML saved to: {args.output}")
    else:
        print(f"\nError: {result.error}")

    print("\nSteps:")
    for step in result.steps:
        status_icon = "✓" if step.status.value == "completed" else "✗"
        print(f"  {status_icon} {step.name} ({step.agent}) - {step.duration_ms}ms")
        if step.error:
            print(f"      Error: {step.error}")

    return 0 if result.success else 1


async def run_bug_fix(args: argparse.Namespace, runtime: AgentRuntime) -> int:
    """Run the bug fix workflow."""
    logger.info("starting_bug_fix_workflow", ticket_id=args.ticket_id)

    workflow = BugFixWorkflow(runtime)
    result = await workflow.execute(
        request=args.description or "Fix pipeline failure",
        ticket_id=args.ticket_id,
        error_message=args.error,
        yaml_path=args.yaml_path,
        notebook_run_id=args.notebook_run_id,
    )

    print("\n" + "=" * 60)
    print("BUG FIX RESULT")
    print("=" * 60)
    print(f"Status: {result.status.value}")
    print(f"Duration: {result.total_duration_ms}ms")

    if result.success:
        if "analysis" in result.artifacts:
            analysis = result.artifacts["analysis"]
            if isinstance(analysis, dict):
                print(f"\nRoot Cause: {analysis.get('root_cause', {}).get('summary', 'Unknown')}")
                fixes = analysis.get("fixes", [])
                if fixes:
                    print("\nRecommended Fixes:")
                    for i, fix in enumerate(fixes[:3], 1):
                        print(f"  {i}. {fix.get('description', 'No description')}")
    else:
        print(f"\nError: {result.error}")

    return 0 if result.success else 1


async def run_create_plugin(args: argparse.Namespace, runtime: AgentRuntime) -> int:
    """Run the plugin development workflow."""
    logger.info("starting_plugin_development", plugin_name=args.name)

    workflow = PluginDevelopmentWorkflow(runtime)
    result = await workflow.execute(
        request=args.requirements or f"Create a {args.type} plugin named {args.name}",
        ticket_id=args.ticket_id,
        plugin_type=args.type,
        plugin_name=args.name,
        requirements=args.requirements,
        require_architect_review=not args.skip_review,
        output_path=args.output,
    )

    print("\n" + "=" * 60)
    print("PLUGIN DEVELOPMENT RESULT")
    print("=" * 60)
    print(f"Status: {result.status.value}")
    print(f"Duration: {result.total_duration_ms}ms")

    if result.success:
        if args.output:
            print(f"\nPlugin saved to: {args.output}")

        if "plugin_code" in result.artifacts:
            print("\nPlugin code generated successfully.")
            print("Use --output to save to a file.")
    else:
        print(f"\nError: {result.error}")

    return 0 if result.success else 1


async def run_process_ticket(args: argparse.Namespace, runtime: AgentRuntime) -> int:
    """Run the end-to-end workflow against an ADO ticket."""
    repo_path = args.repo_path or os.environ.get("REPO_PATH")
    if not repo_path:
        print("Error: --repo-path not given and REPO_PATH env var not set.")
        return 2
    if not Path(repo_path).is_dir():
        print(f"Error: repo path does not exist: {repo_path}")
        return 2

    # Early validation of --from-yaml so the user gets immediate feedback
    # instead of going through runtime / workspace setup first.
    from_yaml = getattr(args, "from_yaml", None)
    if from_yaml:
        fy = Path(from_yaml)
        if not fy.is_file():
            print(f"Error: --from-yaml file not found: {fy}")
            return 2
        try:
            repo_resolved = Path(repo_path).resolve()
            fy_resolved = fy.resolve()
            fy_resolved.relative_to(repo_resolved)
        except ValueError:
            print(
                f"Error: --from-yaml path is not under --repo-path; the "
                f"routed local write would land outside the repo.\n"
                f"  --from-yaml : {fy_resolved}\n"
                f"  --repo-path : {repo_resolved}"
            )
            return 2

    logger.info(
        "starting_process_ticket",
        ticket_id=args.ticket_id,
        table=args.table_name,
        layer=args.layer,
        repo_path=repo_path,
    )

    if args.dry_run:
        print("\nDry run — resolved inputs:")
        print(f"  ticket_id : {args.ticket_id}")
        print(f"  table     : {args.table_name}")
        print(f"  layer     : {args.layer}")
        print(f"  repo_path : {repo_path}")
        print(f"  run_files : {args.run_files or '(all)'}")
        return 0

    workflow = EndToEndTableWorkflow(runtime)
    result = await workflow.execute(
        request=f"Process ticket {args.ticket_id}: {args.table_name} ({args.layer})",
        ticket_id=args.ticket_id,
        repo_path=repo_path,
        table_name=args.table_name,
        layer=args.layer,
        run_files=args.run_files or [],
        from_yaml=getattr(args, "from_yaml", None),
        skip_pr=bool(getattr(args, "skip_pr", False)),
        no_external_writes=bool(getattr(args, "no_external_writes", False)),
        agent_framework_mapping_slice=bool(
            getattr(args, "agent_framework_mapping_slice", False)
        ),
        agent_framework_checkpoint_dir=getattr(
            args, "agent_framework_checkpoint_dir", None
        ),
        agent_framework_resume_checkpoint=getattr(
            args, "agent_framework_resume_checkpoint", None
        ),
    )

    print("\n" + "=" * 60)
    print("END-TO-END WORKFLOW RESULT")
    print("=" * 60)
    print(f"Ticket   : {args.ticket_id}")
    print(f"Table    : {args.table_name} ({args.layer})")
    print(f"Status   : {result.status.value}")
    print(f"Duration : {result.total_duration_ms}ms")

    if not result.success:
        print(f"\nFailed at: {result.error}")

    print("\nSteps:")
    for step in result.steps:
        status_icon = "✓" if step.status.value == "completed" else "✗"
        print(f"  {status_icon} {step.name} ({step.agent}) — {step.duration_ms}ms")
        if step.error:
            err_short = step.error if len(step.error) < 200 else step.error[:200] + "…"
            print(f"      error: {err_short}")

    if result.artifacts:
        print("\nArtifacts produced:")
        for k in result.artifacts:
            print(f"  - {k}")

    return 0 if result.success else 1


async def run_interactive(args: argparse.Namespace, runtime: AgentRuntime) -> int:
    """Run interactive mode."""
    print("\n" + "=" * 60)
    print("BM DATA PLATFORM AGENTS - Interactive Mode")
    print("=" * 60)
    print("\nAvailable commands:")
    print("  new-table <mapping-file>  - Implement a new table")
    print("  fix-bug <description>     - Fix a pipeline bug")
    print("  create-plugin <name>      - Create a new plugin")
    print("  help                      - Show this help")
    print("  quit                      - Exit")
    print()

    while True:
        try:
            user_input = input("agents> ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\nGoodbye!")
            return 0

        if not user_input:
            continue

        parts = user_input.split(maxsplit=1)
        command = parts[0].lower()
        arg = parts[1] if len(parts) > 1 else ""

        if command in ("quit", "exit", "q"):
            print("Goodbye!")
            return 0

        if command == "help":
            print("\nCommands:")
            print("  new-table <mapping-file>  - Implement a new table")
            print("  fix-bug <description>     - Fix a pipeline bug")
            print("  create-plugin <name>      - Create a new plugin")
            print("  quit                      - Exit")
            continue

        if command == "new-table":
            if not arg:
                print("Usage: new-table <mapping-file>")
                continue
            ns = argparse.Namespace(
                mapping_file=arg,
                ticket_id=None,
                output=None,
                require_review=False,
                validation_level="syntax_only",
            )
            await run_new_table(ns, runtime)

        elif command == "fix-bug":
            if not arg:
                print("Usage: fix-bug <error-description>")
                continue
            ns = argparse.Namespace(
                description=arg,
                ticket_id=None,
                error=arg,
                yaml_path=None,
                notebook_run_id=None,
            )
            await run_bug_fix(ns, runtime)

        elif command == "create-plugin":
            if not arg:
                print("Usage: create-plugin <plugin-name>")
                continue
            ns = argparse.Namespace(
                name=arg,
                type="stage",
                requirements=None,
                ticket_id=None,
                output=None,
                skip_review=True,
            )
            await run_create_plugin(ns, runtime)

        else:
            print(f"Unknown command: {command}")
            print("Type 'help' for available commands.")


def run_discovery_init(args: argparse.Namespace) -> int:
    """Scaffold a new engagement repo. Pure file ops — no agent runtime needed."""
    from datetime import date as _date

    from .discovery.scaffolder import (
        ScaffolderError,
        push_command,
        scaffold_engagement,
    )

    start_date: _date | None = None
    if args.start_date:
        try:
            start_date = _date.fromisoformat(args.start_date)
        except ValueError:
            print(f"Error: --start-date must be YYYY-MM-DD, got {args.start_date!r}")
            return 1

    try:
        target = scaffold_engagement(
            target_dir=args.target_dir,
            client=args.client,
            project=args.project,
            start_date=start_date,
            git_init=not args.no_git,
        )
    except ScaffolderError as e:
        print(f"Error: {e}")
        return 1

    print(f"\nEngagement scaffolded at: {target}")
    print(f"  client : {args.client}")
    print(f"  project: {args.project}")
    print(f"  phase  : use_case")
    print(f"  catalog: {target}/02-requirements/requirements-catalog.yaml")

    if args.ado_org and args.ado_project:
        repo_name = args.ado_repo or f"{args.client}-{args.project}".lower().replace(
            " ", "-"
        )
        cmd = push_command(target, args.ado_org, args.ado_project, repo_name)
        print(f"\nTo push to ADO (after `az login`):")
        print(f"  {cmd}")
    else:
        print(
            "\nNo --ado-org/--ado-project given; add a remote + push when ready."
        )

    return 0


def run_discovery_add_reference(args: argparse.Namespace) -> int:
    """Copy a reference doc into the engagement and write its sidecar."""
    from pathlib import Path as _Path

    from .discovery.repo import EngagementRepo, EngagementRepoError

    try:
        repo = EngagementRepo(args.engagement)
        entry = repo.add_reference(
            _Path(args.file),
            title=args.title,
            description=args.description,
            added_by=args.added_by,
            source=args.source,
            classification=args.classification,
        )
    except (EngagementRepoError, ValueError) as e:
        print(f"Error: {e}")
        return 1

    print(f"\nReference added: {entry.id}")
    print(f"  title         : {entry.title}")
    print(f"  content_type  : {entry.content_type}")
    print(f"  classification: {entry.classification or '(none)'}")
    print(f"  hash_sha256   : {entry.hash_sha256[:12]}…")
    print(f"  source        : {entry.source or '(unspecified)'}")
    print(f"\nThe extractor sub-agent will now see this doc in list_references().")
    return 0


def run_synth_brief(args: argparse.Namespace) -> int:
    """`dp-agents synth brief` — interactive scenario-brief wizard."""
    from .synthetics.wizard import run_wizard

    run_wizard(Path(args.out))
    print("\nNext: dp-agents synth generate --brief "
          f"{args.out} --out examples/engagements/<name>")
    return 0


def run_synth_generate(args: argparse.Namespace) -> int:
    """`dp-agents synth generate` — brief → checked fixture on disk."""
    from .synthetics.workflow import generate_engagement, load_brief

    brief = load_brief(Path(args.brief))
    result = generate_engagement(brief, Path(args.out))
    if not result.ok:
        print("Generation FAILED the consistency gate:")
        for p in result.problems:
            print(f"  - {p}")
        return 1
    spec = result.spec
    print(f"Fixture generated at {args.out}")
    print(f"  meetings   : {len(spec.meetings)} transcripts")
    print(f"  emails     : {len(spec.emails)}")
    print(f"  tables     : {len(spec.tables)} CSVs")
    print(f"  planted DQ : {len(spec.planted)} (all verified)")
    print(f"  decisions  : {len(spec.decisions)} ADRs")
    print(f"  quotes     : {len(spec.quotes)} citable, all embedded verbatim")
    print("Golden catalogue: expected/requirements-catalog.yaml (schema-valid)")
    return 0


def main() -> int:
    """Main entry point."""
    parser = create_parser()
    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        return 1

    # Discovery commands don't need the agent runtime — they're file ops.
    # Dispatch them before runtime initialisation so the scaffolder works
    # without ANTHROPIC_API_KEY etc. being set.
    if args.command == "discovery":
        if not getattr(args, "discovery_command", None):
            parser.parse_args([args.command, "--help"])  # show subcommand help
            return 1
        if args.discovery_command == "init":
            return run_discovery_init(args)
        if args.discovery_command == "add-reference":
            return run_discovery_add_reference(args)
        parser.print_help()
        return 1

    # Synthetics commands are deterministic file ops — no runtime needed.
    if args.command == "synth":
        if not getattr(args, "synth_command", None):
            parser.parse_args([args.command, "--help"])
            return 1
        if args.synth_command == "brief":
            return run_synth_brief(args)
        if args.synth_command == "generate":
            return run_synth_generate(args)
        parser.print_help()
        return 1

    # Initialize runtime
    config_path = Path(args.config) if args.config else None
    try:
        runtime = AgentRuntime(config_path=config_path)
    except Exception as e:
        logger.error("failed_to_initialize_runtime", error=str(e))
        print(f"Error: Failed to initialize runtime: {e}")
        print("\nMake sure you have set the required environment variables:")
        print("  - ANTHROPIC_API_KEY")
        print("  - AZURE_DEVOPS_PAT (for ADO integration)")
        print("  - FABRIC_WORKSPACE_ID (for Fabric integration)")
        return 1

    # Run the appropriate command
    if args.command == "new-table":
        return asyncio.run(run_new_table(args, runtime))
    elif args.command == "fix-bug":
        return asyncio.run(run_bug_fix(args, runtime))
    elif args.command == "create-plugin":
        return asyncio.run(run_create_plugin(args, runtime))
    elif args.command == "interactive":
        return asyncio.run(run_interactive(args, runtime))
    elif args.command == "process-ticket":
        return asyncio.run(run_process_ticket(args, runtime))
    else:
        parser.print_help()
        return 1


if __name__ == "__main__":
    sys.exit(main())
