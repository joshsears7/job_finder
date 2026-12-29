"""The CareerIQ framework contract: registry.py maps every module and store, the career hub
connects the tools. These tests fail when something joins the system unannounced."""

import ast
import datetime as dt
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _py_files():
    files = [p for d in (ROOT, ROOT / "pages", ROOT / "scripts") for p in d.glob("*.py")]
    return {str(p.relative_to(ROOT)) for p in files}


def test_every_module_is_registered_and_exists():
    import registry

    listed = registry.all_listed()
    have = _py_files()
    assert not have - set(listed), f"add these to registry.py: {sorted(have - set(listed))}"
    assert not set(listed) - have, f"registry lists missing files: {sorted(set(listed) - have)}"
    stages = set(registry.STAGES)
    for name, stage in {**registry.PAGES, **registry.LIBRARIES}.items():
        assert stage in stages, f"{name}: unknown stage {stage}"
    for name, c in registry.COMPONENTS.items():
        assert c["stage"] in stages, name
        assert c["trigger"].split(":")[0] in ("launchd", "gha", "manual"), name


def _imports(path: Path) -> set:
    tree = ast.parse(path.read_text())
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.add(node.module.split(".")[0])
    return out


def test_nothing_live_imports_a_dormant_module():
    import registry

    dormant_mods = {Path(d).stem for d in registry.DORMANT if not d.startswith("pages/")}
    for rel in _py_files() - set(registry.DORMANT):
        hits = _imports(ROOT / rel) & dormant_mods
        assert not hits, f"{rel} imports dormant {hits}: wake it in registry.py first"


def test_dormant_pages_are_not_in_the_nav():
    import registry

    app = (ROOT / "app.py").read_text()
    for d in registry.DORMANT:
        if d.startswith("pages/"):
            assert f'st.Page("{d}"' not in app, f"{d} is DORMANT but routed in app.py"


def test_stores_match_guest_lifecycle(all_stores):
    import guest
    import registry

    guest_tables = {t for tables in guest._STORES.values() for t in tables}
    registered = {t for tables in registry.STORES.values() for t in tables}
    assert guest_tables <= registered, f"register in registry.STORES: {guest_tables - registered}"
    assert registered - registry.CLEARED_BY_HAND <= guest_tables, (
        f"not purged with the account: {registered - registry.CLEARED_BY_HAND - guest_tables}"
    )
    # Every table with a user_id column, once every store has been created, is registered.
    guest._ensure_stores()
    for db_file in all_stores.glob("*.db"):
        con = sqlite3.connect(db_file)
        for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
            if "user_id" in cols:
                assert table in registered, (
                    f"{db_file.name}:{table} has user_id but isn't in registry.STORES"
                )
        con.close()


def test_every_hub_kind_is_wired_both_ways():
    import registry

    for kind, spec in registry.HUB_KINDS.items():
        assert spec["key"] in ("job", "company"), kind
        for rel in spec["posted_by"]:
            src = (ROOT / rel).read_text()
            assert f'"{kind}"' in src and "career_hub.post(" in src, f"{rel} doesn't post {kind}"
        for rel in spec["read_by"]:
            src = (ROOT / rel).read_text()
            assert (
                "career_hub.get(" in src and f'"{kind}"' in src
            ) or "career_hub.for_job(" in src, f"{rel} doesn't read {kind}"


@pytest.fixture
def hub(all_stores):
    import career_hub

    return career_hub


def test_hub_post_get_replace_and_isolation(hub):
    job = {"company": "Acme, Inc.", "title": "Marketing Analyst", "id": "saved_12"}
    same_job_elsewhere = {"company": "ACME INC", "title": "marketing analyst", "id": "abc123"}
    assert hub.job_key(job) == hub.job_key(same_job_elsewhere)
    hub.post("fit_assessment", hub.job_key(job), "first", user_id=1)
    hub.post("fit_assessment", hub.job_key(job), "second", user_id=1)
    assert hub.get("fit_assessment", hub.job_key(job), user_id=1) == "second"
    assert hub.get("fit_assessment", hub.job_key(job), user_id=2) is None, "per-user"
    hub.post("company_brief", hub.company_key("Acme Inc"), {"summary": "s"}, user_id=1)
    facts = hub.for_job(same_job_elsewhere, user_id=1)
    assert facts == {"fit_assessment": "second", "company_brief": {"summary": "s"}}
    assert hub.heartbeats()["fit_assessment"]["rows"] == 1
    with pytest.raises(KeyError):
        hub.post("not_a_kind", "k", 1, user_id=1)


def test_hub_ttl_expires(hub, monkeypatch):
    import registry

    hub.post("company_brief", "co:x", {"summary": "s"}, user_id=1)
    later = dt.datetime.now() + dt.timedelta(
        hours=registry.HUB_KINDS["company_brief"]["ttl_hours"] + 1
    )

    class _Later(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return later

    monkeypatch.setattr(hub, "datetime", _Later)
    assert hub.get("company_brief", "co:x", user_id=1) is None


def test_hub_rows_are_purged_with_a_guest(hub):
    import guest

    hub.post("cover_letter", "job:a|b", "letter", user_id=77)
    guest._erase_all(77)
    assert hub.get("cover_letter", "job:a|b", user_id=77) is None
