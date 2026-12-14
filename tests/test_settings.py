"""Trader settings (dashboard Settings page): validation, applying over the file, and the API round trip."""

from __future__ import annotations

from datetime import time

import pytest
from sqlalchemy import delete

from app.core.config import load_config
from app.db.models import Setting, SettingChange
from app.db.repos import learning as learning_repo
from app.db.repos import settings as repo
from app.learning import challenger as ch
from app.learning import overrides as ov
from tests.conftest import ROOT
from tests.test_api import client  # noqa: F401 (fixture)

CFG = load_config(ROOT / "config" / "tradepilot.yaml")
NOTE = "settings test"


def test_every_setting_is_in_the_config_and_none_is_learnable():
    cur = ov.current_settings(CFG.config)
    assert set(cur) == set(ov.SETTINGS)
    assert not set(ov.SETTINGS) & set(ov.LEARNABLE)
    assert cur["strategy.max_taken"] == 2 and cur["vetoes.start"] == "09:30" and cur["vetoes.disabled"] == []
    assert (
        cur["delivery.paper_auto_take"] is True
    )  # paper trading: cards taken into the journal by themselves
    off = ov.apply(CFG.config, {"delivery.paper_auto_take": False})
    assert off.delivery.paper_auto_take is False and CFG.config.delivery.paper_auto_take is True
    # each file value passes its own bounds: the page never shows a value it would refuse
    assert ov.validate_settings(cur) == dict(sorted(cur.items()))
    for k, st in ov.SETTINGS.items():
        assert st.group and st.meaning, k
        assert (st.kind in ("choice", "multi")) == bool(st.choices), k


def test_validate_settings():
    ok = ov.validate_settings({
        "strategy.max_taken": 3.0, "strategy.capital": 250000, "strategy.capital_pool": False,
        "vetoes.end": time(14, 0), "vetoes.disabled": [10, 4, 4], "strategy.card_limit": "per_side",
    })  # fmt: skip
    assert ok["strategy.max_taken"] == 3 and isinstance(ok["strategy.max_taken"], int)
    assert ok["vetoes.end"] == "14:00" and ok["vetoes.disabled"] == [4, 10]
    bad = [
        ({"strategy.max_taken": 0}, "between 1 and 10"),
        ({"strategy.max_taken": 2.5}, "whole number"),
        ({"strategy.capital_pool": 1}, "true or false"),
        ({"strategy.capital": True}, "must be a number"),
        ({"strategy.card_limit": "all"}, "one of taken, per_side"),
        ({"vetoes.disabled": [2]}, "list of 4, 9, 10"),
        ({"vetoes.end": "2pm"}, "HH:MM"),
        ({"vetoes.end": "15:30"}, "between 09:30 and 15:15"),
        ({"strategy.s_min": 0.3}, "not a setting"),
    ]
    for value, msg in bad:
        with pytest.raises(ValueError, match=msg):
            ov.validate_settings(value)


def test_apply_settings_with_learned_values_and_cross_checks():
    new = ov.apply(CFG.config, {"strategy.max_taken": 3, "strategy.risk_pct.High": 1.5, "vetoes.end": "14:00",
                                "strategy.s_min": 0.35})  # fmt: skip
    assert new.strategy.max_taken == 3 and new.strategy.risk_pct["High"] == 1.5
    assert new.vetoes.end == time(14, 0) and new.strategy.s_min == 0.35
    assert new.strategy.risk_pct["Medium"] == CFG.config.strategy.risk_pct["Medium"]
    with pytest.raises(ValueError, match="entry window"):
        ov.apply(CFG.config, {"vetoes.end": "15:15", "strategy.plan.force_exit": "15:00"})
    with pytest.raises(ValueError, match="High >= Medium >= Low"):
        ov.apply(CFG.config, {"strategy.risk_pct.Low": 2.0})
    v = ov.effective_version(CFG.version, {"strategy.max_taken": 3})
    assert v.startswith("L") and "strategy.max_taken: 3" in ov.effective_text(
        CFG.text, {"strategy.max_taken": 3}
    )


async def test_settings_api_and_effective_config(client):  # noqa: F811
    st = client._transport.app.state.tp  # type: ignore[attr-defined]
    async with st.sessions() as s:
        if await repo.current(s):
            pytest.skip("settings are set in this database; not touching them")
    assert (await client.post("/api/v1/auth/login", json={"password": "pw"})).status_code == 200
    try:
        r = await client.get("/api/v1/settings")
        assert r.status_code == 200
        body = r.json()
        rows = {x["key"]: x for x in body["settings"]}
        assert rows["strategy.max_taken"]["value"] == 2 and not rows["strategy.max_taken"]["overridden"]
        assert rows["vetoes.disabled"]["choices"] == [4, 9, 10]
        # a bad value or a bad combination changes nothing
        bad = await client.put("/api/v1/settings", json={"changes": {"strategy.max_taken": 99}})
        assert bad.status_code == 422 and "between 1 and 10" in bad.json()["detail"]
        bad = await client.put("/api/v1/settings", json={"changes": {"strategy.risk_pct.Low": 2.5}})
        assert bad.status_code == 422 and "High >= Medium >= Low" in bad.json()["detail"]
        bad = await client.put("/api/v1/settings", json={"changes": {"strategy.s_min": 0.4}})
        assert bad.status_code == 422 and "not a setting" in bad.json()["detail"]
        # change two, one of them to the file's own value: only the real change is stored
        changes = {"strategy.max_taken": 3, "strategy.capital": 500000, "vetoes.end": "14:00"}
        r = await client.put("/api/v1/settings", json={"changes": changes, "note": NOTE})
        assert r.status_code == 200, r.text
        body = r.json()
        rows = {x["key"]: x for x in body["settings"]}
        assert rows["strategy.max_taken"]["value"] == 3 and rows["strategy.max_taken"]["overridden"]
        assert rows["strategy.max_taken"]["file_value"] == 2
        assert rows["vetoes.end"]["value"] == "14:00" and not rows["strategy.capital"]["overridden"]
        assert body["effective_version"] != body["base_version"]
        top = {(h["key"], h["old"], h["new"], h["note"]) for h in body["history"][:2]}
        assert top == {("strategy.max_taken", None, 3, NOTE), ("vetoes.end", None, "14:00", NOTE)}
        # what the strategy worker runs from its next pipeline run
        async with st.sessions() as s:
            eff = await ch.effective(s, st.cfg, st.loaded.version)
            champ = await learning_repo.champion(s)
        assert eff.cfg.strategy.max_taken == 3 and eff.cfg.vetoes.end == time(14, 0)
        assert eff.overrides["strategy.max_taken"] == 3 and eff.version == body["effective_version"]
        if champ is not None:  # settings never become part of a champion
            assert not set(champ.overrides or {}) & set(ov.SETTINGS)
        # null puts one back to the file; reset puts back the rest
        r = await client.put("/api/v1/settings", json={"changes": {"strategy.max_taken": None}, "note": NOTE})
        rows = {x["key"]: x for x in r.json()["settings"]}
        assert rows["strategy.max_taken"]["value"] == 2 and not rows["strategy.max_taken"]["overridden"]
        assert rows["vetoes.end"]["overridden"]
        r = await client.post("/api/v1/settings/reset", json={"note": NOTE})
        assert r.status_code == 200 and not any(x["overridden"] for x in r.json()["settings"])
        async with st.sessions() as s:
            assert await repo.current(s) == {}
            eff = await ch.effective(s, st.cfg, st.loaded.version)
        assert eff.cfg.vetoes.end == st.cfg.vetoes.end
    finally:
        async with st.sessions.begin() as s:
            await s.execute(delete(Setting))
            await s.execute(delete(SettingChange).where(SettingChange.note == NOTE))
