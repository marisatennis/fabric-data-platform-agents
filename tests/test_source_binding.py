"""Offline source-to-connector binding tests."""

from data_platform_agents.modelling.source_binding import resolve_source_bindings


def test_explicit_source_id_binding_wins_exactly():
    """An engagement manifest is authoritative over any name-based guess."""
    sources = [{"id": "S-001", "name": "Salesforce CRM"}]
    manifest = {
        "S-001": {
            "connector": "salesforce-prod",
            "tables": ["Account", "Contact"],
            "fk_hints": [{"from": "Contact.AccountId", "to": "Account.Id"}],
        },
        "Salesforce CRM": {
            "connector": "wrong-name-match",
            "tables": ["Lead"],
        },
    }

    result = resolve_source_bindings(sources, manifest)

    assert len(result.bound) == 1
    assert result.bound[0].source_id == "S-001"
    assert result.bound[0].connector == "salesforce-prod"
    assert result.bound[0].tables == ("Account", "Contact")
    assert result.bound[0].foreign_key_hints == (
        {"from": "Contact.AccountId", "to": "Account.Id"},
    )
    assert result.unresolved == []


def test_name_only_manifest_entry_uses_fuzzy_fallback():
    """Minor catalogue/manifest naming drift should not require keyword glue."""
    sources = [{"id": "S-002", "name": "Custodian transaction feed"}]
    manifest = {
        "Custodian Transactions": {
            "connector": "sftp-custodian",
            "tables": ["transactions"],
        }
    }

    result = resolve_source_bindings(sources, manifest)

    assert result.bound[0].source_id == "S-002"
    assert result.bound[0].connector == "sftp-custodian"
    assert result.unresolved == []


def test_unbindable_source_is_reported_not_dropped():
    """Starved profiler input must be visible to the caller and run report."""
    sources = [{"id": "S-003", "name": "Unknown legacy ledger"}]
    manifest = {
        "Salesforce CRM": {
            "connector": "salesforce-prod",
            "tables": ["Account"],
        }
    }

    result = resolve_source_bindings(sources, manifest)

    assert result.bound == []
    assert len(result.unresolved) == 1
    assert result.unresolved[0].source_id == "S-003"
    assert result.unresolved[0].name == "Unknown legacy ledger"
    assert "no explicit or fuzzy" in result.unresolved[0].reason


def test_manifest_entry_without_connector_is_unresolved():
    """A matched name without an executable connector is still not a binding."""
    result = resolve_source_bindings(
        [{"id": "S-004", "name": "ERP"}],
        {"ERP": {"tables": ["orders"]}},
    )

    assert result.bound == []
    assert "has no connector" in result.unresolved[0].reason
