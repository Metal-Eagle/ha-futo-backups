import io
import json
import os
import tarfile

import pytest

from homeassistant.components.backup import AgentBackup, BackupAgentError, BackupNotFound
from homeassistant.components.backup.const import DATA_MANAGER
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.setup import async_setup_component

from custom_components.futo_backup.backup import FutoBackupAgent, _pack
from custom_components.futo_backup.config_flow import clean_key, new_key

D = "futo_backup"


async def login(hass, flow):
    """Approve the code and wait for the next step."""
    assert flow["type"] == "progress" and flow["description_placeholders"]["code"] == "ABCD-EFGH"
    await hass.async_block_till_done()
    return await hass.config_entries.flow.async_configure(flow["flow_id"])


async def add(hass, futo):
    """Set up through the real config flow and return the entry."""
    flow = await login(hass, await hass.config_entries.flow.async_init(D, context={"source": "user"}))
    assert flow["type"] == "menu", flow
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"next_step_id": "new"})
    key = flow["description_placeholders"]["key"]
    wrong = await hass.config_entries.flow.async_configure(flow["flow_id"], {"repeat": "nope"})
    assert wrong["errors"] == {"repeat": "key_differs"} and futo.repos == []
    done = await hass.config_entries.flow.async_configure(flow["flow_id"], {"repeat": key.lower().replace("-", " ")})
    await hass.async_block_till_done()
    assert done["type"] == "create_entry", done
    assert done["result"].state is ConfigEntryState.LOADED
    assert futo.sessions == set()  # Only the limited token is left.
    assert done["result"].data["token"] == "fbt_1"
    return done["result"]


def details(data, backup_id="abc"):
    return AgentBackup(
        addons=[], backup_id=backup_id, date="2026-12-27T05:00:00+01:00", database_included=True,
        extra_metadata={"instance_id": "x", "with_automatic_settings": True}, folders=[],
        homeassistant_included=True, homeassistant_version="2026.12.3", name="Test, met komma é",
        protected=False, size=len(data),
    )


def opener(data, fail_at=None):
    async def stream():
        for i in range(0, len(data), 65536):
            if fail_at is not None and i >= fail_at:
                raise RuntimeError("stream broke")
            yield data[i : i + 65536]

    async def open_stream():
        return stream()

    return open_stream


async def read(agent, backup_id):
    return b"".join([chunk async for chunk in await agent.async_download_backup(backup_id)])


async def test_round_trip(hass, futo):
    agent = FutoBackupAgent(hass, await add(hass, futo))
    data = os.urandom(20_000_000)
    seen = []
    backup = details(data)
    await agent.async_upload_backup(
        open_stream=opener(data), backup=backup, on_progress=lambda *, bytes_uploaded, **kw: seen.append(bytes_uploaded)
    )
    assert seen[-1] == len(data)
    assert futo.reports == [("repo0-0000", "start", None), ("repo0-0000", "end", "complete")]
    assert await agent.async_list_backups() == [backup]
    assert await agent.async_get_backup("abc") == backup
    assert await read(agent, "abc") == data
    assert not any(b"Test, met" in f.read_bytes() for f in futo.store.rglob("*") if f.is_file())

    def used():
        return sum(f.stat().st_size for f in futo.store.rglob("*") if f.is_file())

    before = used()
    await agent.async_delete_backup("abc")
    assert await agent.async_list_backups() == []
    assert used() < before / 100  # The space is really free.
    for call in (agent.async_get_backup, agent.async_delete_backup, agent.async_download_backup):
        with pytest.raises(BackupNotFound):
            await call("abc")


@pytest.mark.parametrize("case", ["broken", "short"])
async def test_half_backup_is_never_saved(hass, futo, case):
    agent = FutoBackupAgent(hass, await add(hass, futo))
    data = os.urandom(5_000_000)
    stream = opener(data, fail_at=3_000_000) if case == "broken" else opener(data[:-1])
    with pytest.raises(RuntimeError if case == "broken" else BackupAgentError):
        await agent.async_upload_backup(open_stream=stream, backup=details(data), on_progress=lambda **kw: None)
    assert await agent.async_list_backups() == []
    assert [r[1:] for r in futo.reports] == [("start", None), ("end", "failed")]
    # And the next one works.
    await agent.async_upload_backup(open_stream=opener(data), backup=details(data), on_progress=lambda **kw: None)
    assert await read(agent, "abc") == data


async def test_backup_survives_a_refused_report(hass, futo):
    agent = FutoBackupAgent(hass, await add(hass, futo))
    futo.report_status = 403
    data = os.urandom(1_000_000)
    await agent.async_upload_backup(open_stream=opener(data), backup=details(data), on_progress=lambda **kw: None)
    assert len(futo.reports) == 2
    assert await read(agent, "abc") == data


async def test_cancelled_backup_is_reported(hass, futo):
    import asyncio

    agent = FutoBackupAgent(hass, await add(hass, futo))
    waiting = asyncio.Event()

    async def open_stream():
        async def stream():
            yield b"x"
            waiting.set()
            await asyncio.Event().wait()
        return stream()

    task = asyncio.create_task(
        agent.async_upload_backup(open_stream=open_stream, backup=details(b"xx"), on_progress=lambda **kw: None)
    )
    await waiting.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert futo.reports[-1][1:] == ("end", "cancelled")


async def test_old_token_asks_for_a_new_sign_in(hass, futo):
    entry = await add(hass, futo)
    assert not hass.config_entries.flow.async_progress()
    hass.config_entries.async_update_entry(entry, data={k: v for k, v in entry.data.items() if k != "can_report"})
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED  # Backups go on meanwhile.
    (flow,) = hass.config_entries.flow.async_progress()
    flow = await login(hass, await hass.config_entries.flow.async_configure(flow["flow_id"], {}))
    await hass.async_block_till_done()
    assert flow["reason"] == "reauth_successful"
    assert entry.data["can_report"] and entry.data["token"] == "fbt_2" and set(futo.tokens.values()) == {"fbt_2"}
    assert not hass.config_entries.flow.async_progress()


async def test_home_assistant_makes_and_reads_a_backup(hass, futo, hass_client):
    """Through Home Assistant's own backup manager, as the interface does."""
    assert await async_setup_component(hass, "backup", {})
    assert await async_setup_component(hass, "http", {})
    entry = await add(hass, futo)
    manager = hass.data[DATA_MANAGER]
    agent_id = f"{D}.{entry.entry_id}"
    assert manager.backup_agents[agent_id].name == "FUTO Backups"
    (await hass.async_add_executor_job(lambda: open(hass.config.path("hello.yaml"), "w"))).close()
    await manager.async_create_backup(
        agent_ids=[agent_id], include_addons=None, include_all_addons=False, include_database=False,
        include_folders=None, include_homeassistant=True, name="Nightly", password="hunter2",
    )
    await hass.async_block_till_done()
    backups, errors = await manager.async_get_backups()
    assert not errors
    (backup,) = backups.values()
    assert backup.name == "Nightly" and list(backup.agents) == [agent_id]

    client = await hass_client()
    response = await client.get(f"/api/backup/download/{backup.backup_id}?agent_id={agent_id}")
    assert response.status == 200
    body = await response.read()
    names = tarfile.open(fileobj=io.BytesIO(body)).getnames()
    assert any("backup.json" in n for n in names) and any("homeassistant.tar" in n for n in names)
    assert await manager.async_delete_backup(backup.backup_id) == {}
    assert (await manager.async_get_backups())[0] == {}

    # Removing the integration removes the location.
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert agent_id not in manager.backup_agents


async def test_new_machine_opens_old_backup(hass, futo):
    entry = await add(hass, futo)
    data = os.urandom(1_000_000)
    await FutoBackupAgent(hass, entry).async_upload_backup(
        open_stream=opener(data), backup=details(data), on_progress=lambda **kw: None
    )
    key, repo = entry.data["recovery_key"], entry.data["repository_id"]
    await hass.config_entries.async_remove(entry.entry_id)

    flow = await login(hass, await hass.config_entries.flow.async_init(D, context={"source": "user"}))
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"next_step_id": "existing"})
    bad = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"repository_id": repo, "recovery_key": new_key()}
    )
    assert bad["errors"] == {"recovery_key": "wrong_key"}
    done = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"repository_id": repo, "recovery_key": key.lower()}
    )
    await hass.async_block_till_done()
    assert await read(FutoBackupAgent(hass, done["result"]), "abc") == data


async def test_sign_in_again(hass, futo):
    entry = await add(hass, futo)
    futo.tokens = {"id1": "fbt_revoked"}
    with pytest.raises(BackupAgentError):
        await FutoBackupAgent(hass, entry).async_list_backups()
    await hass.async_block_till_done()
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "reauth_confirm"
    done = await login(hass, await hass.config_entries.flow.async_configure(flow["flow_id"], {}))
    await hass.async_block_till_done()
    assert done["reason"] == "reauth_successful" and entry.state is ConfigEntryState.LOADED
    assert futo.tokens == {"id2": "fbt_2"} and futo.sessions == set()  # The old token is gone.


async def test_sign_in_with_another_account(hass, futo):
    entry = await add(hass, futo)
    futo.repos = [{"id": "other", "name": "x"}]
    entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    (flow,) = hass.config_entries.flow.async_progress()
    done = await login(hass, await hass.config_entries.flow.async_configure(flow["flow_id"], {}))
    assert done["reason"] == "other_account" and entry.data["token"] == "fbt_1"


async def test_sign_in_refused_or_closed(hass, futo):
    futo.poll = ["PENDING", "FAILURE"]
    flow = await login(hass, await hass.config_entries.flow.async_init(D, context={"source": "user"}))
    assert flow["type"] == "abort" and flow["reason"] == "login_failed"
    # Closing the window after signing in ends the sign-in too, and leaves nothing behind.
    flow = await login(hass, await hass.config_entries.flow.async_init(D, context={"source": "user"}))
    assert futo.sessions == {"sess1"}
    hass.config_entries.flow.async_abort(flow["flow_id"])
    await hass.async_block_till_done()
    assert futo.sessions == set() and futo.tokens == {} and futo.repos == []


async def test_sign_in_has_its_own_cookies(hass, futo):
    flow = await hass.config_entries.flow.async_init(D, context={"source": "user"})
    session = hass.config_entries.flow._progress[flow["flow_id"]]._api._session
    assert session.cookie_jar is not async_get_clientsession(hass).cookie_jar
    hass.config_entries.flow.async_abort(flow["flow_id"])
    await hass.async_block_till_done()


@pytest.mark.parametrize(("step", "field"), [("new", "repeat"), ("existing", "recovery_key")])
async def test_recovery_key_is_hidden_while_typing(hass, futo, step, field):
    flow = await login(hass, await hass.config_entries.flow.async_init(D, context={"source": "user"}))
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"next_step_id": step})
    assert flow["data_schema"].schema[field].config["type"] == "password"
    hass.config_entries.flow.async_abort(flow["flow_id"])
    await hass.async_block_till_done()


async def test_futo_down(hass, futo):
    entry = await add(hass, futo)
    futo.status = 500
    with pytest.raises(BackupAgentError, match="500"):
        await FutoBackupAgent(hass, entry).async_list_backups()
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_errors_hide_the_password(hass, futo):
    agent = FutoBackupAgent(hass, await add(hass, futo))
    futo.port += 1 if futo.port < 65535 else -1
    # Restic keeps trying for 15 minutes, so ask it once.
    process = await agent._data.restic._start("snapshots", "--no-lock", "--stuck-request-timeout", "1s", "-o", "rest.connections=1")
    import asyncio
    try:
        async with asyncio.timeout(4):
            out = b"".join(await process.communicate())
    except TimeoutError:
        process.kill()
        out = b"".join([await process.stdout.read(), await process.stderr.read()])
        await process.wait()
    assert b"secretjwt" not in out


def at_futo(repo, name, schedule=None, **metrics):
    return {
        "id": repo, "name": name, "metrics": {"sizeBytes": 0, **metrics}, "schedule": schedule,
        "meter": {"sizeBytes": 7_000_000_000, "objectCount": 4, "lastUpdated": "2026-12-27T11:30:09.347+00:00"},
    }


async def test_sensors(hass, futo):
    entry = await add(hass, futo)
    coordinator = entry.runtime_data.coordinator
    done = {"lastBackup": "2026-12-27T10:35:15.894+00:00", "lastBackupStatus": "complete", "lastBackupDuration": 90000}
    futo.repos = [
        at_futo("r1", "Immich", {"paused": False, "overdueSince": None}, **done),
        at_futo("r2", "Empty", lastBackup=None, lastBackupStatus=None, lastBackupDuration=None),
    ]

    async def refresh():
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    def state(name):
        found = hass.states.get(name)
        return found and found.state

    await refresh()  # Backups that are new at FUTO appear without a restart.
    assert state("sensor.futo_immich_status") == "complete"
    assert state("sensor.futo_immich_last_backup") == "2026-12-27T10:35:15+00:00"
    assert float(state("sensor.futo_immich_size_at_futo")) == 7
    assert float(state("sensor.futo_immich_duration_of_last_backup")) == 1.5
    assert state("binary_sensor.futo_immich_overdue") == "off"
    assert state("sensor.futo_empty_status") == "never"
    assert state("sensor.futo_empty_last_backup") == "unknown"
    assert state("binary_sensor.futo_empty_overdue") is None
    assert float(state("sensor.futo_backups_total_size_at_futo")) == 14
    assert state("sensor.futo_home_assistant_status") is None  # Deleted at FUTO.

    futo.repos[0]["schedule"]["overdueSince"] = "2026-12-28T10:00:00+00:00"
    futo.repos[0]["metrics"]["lastBackupStatus"] = "failed"
    futo.repos[1]["schedule"] = {"paused": False, "overdueSince": None}
    await refresh()
    assert state("binary_sensor.futo_immich_overdue") == "on" and state("sensor.futo_immich_status") == "failed"
    assert state("binary_sensor.futo_empty_overdue") == "off"

    futo.status = 500
    await refresh()
    assert state("sensor.futo_immich_status") == "unavailable"
    futo.status = 200
    del futo.repos[1]
    await refresh()
    assert state("sensor.futo_immich_status") == "failed" and state("sensor.futo_empty_status") is None
    assert await hass.config_entries.async_unload(entry.entry_id)


def test_key_and_details():
    key = new_key()
    assert len(key) == 39 and clean_key(key.replace("-", "").lower()) == key
    assert "," not in _pack(details(b""))


def test_translations_have_the_same_texts():
    from pathlib import Path

    def keys(value, path=""):
        return {path} if isinstance(value, str) else {k for n, v in value.items() for k in keys(v, f"{path}/{n}")}

    base = Path(__file__).parent.parent / "custom_components" / D
    en, nl, strings = (json.loads((base / f).read_text()) for f in ("translations/en.json", "translations/nl.json", "strings.json"))
    assert keys(en) == keys(nl) and strings == en
