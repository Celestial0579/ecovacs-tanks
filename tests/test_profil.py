"""Eingriff in das echte deebot-client (Fassung wie in Home Assistant, siehe requirements_test.txt)."""

from __future__ import annotations

from collections.abc import Generator
import dataclasses
import importlib
import threading
from unittest.mock import AsyncMock, patch

from deebot_client import hardware
from deebot_client.commands import StationAction
from deebot_client.events import LifeSpan
from pytest_homeassistant_custom_component.common import MockConfigEntry
import pytest

from homeassistant.config_entries import ConfigEntryState, OperationNotAllowed
from homeassistant.core import HomeAssistant

from custom_components.ecovacs_tanks import (
    DOMAIN,
    ERWEITERUNGEN,
    STATIONSAKTIONEN,
    _URZUSTAENDE,
    _erweitere,
    _nicht_ausgeliefert,
    _wiederherstellen,
    _zuruecksetzen,
)

KLASSE = "z4lvk7"


@pytest.fixture(autouse=True)
def leerer_zwischenspeicher() -> Generator[None]:
    hardware._DEVICES.clear()
    _URZUSTAENDE.clear()
    yield
    hardware._DEVICES.clear()
    _URZUSTAENDE.clear()


def _erweitern() -> tuple[tuple, dict, dict]:
    originale: dict = {}
    erweitert: dict = {}
    ergebnis = _erweitere(KLASSE, ERWEITERUNGEN[KLASSE], STATIONSAKTIONEN[KLASSE], originale, erweitert)
    return ergebnis, originale, erweitert


def test_profil_wird_ergaenzt() -> None:
    (ok, meldung, neu_laden), originale, erweitert = _erweitern()
    assert ok and not neu_laden, meldung
    caps = hardware._DEVICES[KLASSE].capabilities
    erwartet = {LifeSpan.BRUSH, LifeSpan.FILTER, LifeSpan.SIDE_BRUSH, LifeSpan.DUST_BAG, LifeSpan.ROUND_MOP, LifeSpan.UNIT_CARE}
    assert set(caps.life_span.types) == erwartet
    # Originalabfrage unverändert, jede Ergänzung in einer eigenen Abfrage (siehe die Falle im
    # Modulkopf): eine abgelehnte Ergänzung reißt so nichts anderes mit.
    original = importlib.import_module(f"deebot_client.hardware.{KLASSE}").get_device_info().capabilities
    abfragen = [list(abfrage._args) for abfrage in caps.life_span.get]
    assert abfragen[: len(original.life_span.get)] == [list(a._args) for a in original.life_span.get]
    ergaenzt = abfragen[len(original.life_span.get) :]
    assert sorted(ergaenzt) == sorted([[t.value] for t in (LifeSpan.DUST_BAG, LifeSpan.ROUND_MOP, LifeSpan.UNIT_CARE)])
    assert {wert for abfrage in abfragen for wert in abfrage} == {t.value for t in erwartet}
    assert set(caps.station.action.types) == {StationAction.EMPTY_DUSTBIN, StationAction.DRY_MOP, StationAction.CLEAN_BASE}
    assert originale == {KLASSE: None}
    assert erweitert[KLASSE] is hardware._DEVICES[KLASSE]


def test_die_bibliothek_braucht_den_eingriff_noch() -> None:
    """Schlägt fehl, sobald deebot-client das Profil selbst vervollständigt: dann Eintrag streichen."""
    import importlib

    original = importlib.import_module(f"deebot_client.hardware.{KLASSE}").get_device_info().capabilities
    assert LifeSpan.DUST_BAG not in original.life_span.types
    assert getattr(original, "station", None) is None


def test_schon_aufgeloestes_profil_verlangt_neuladen() -> None:
    import importlib

    hardware._DEVICES[KLASSE] = importlib.import_module(f"deebot_client.hardware.{KLASSE}").get_device_info()
    vorher = hardware._DEVICES[KLASSE]
    (ok, _meldung, neu_laden), originale, _ = _erweitern()
    assert ok and neu_laden
    _zuruecksetzen(originale)
    assert hardware._DEVICES[KLASSE] is vorher


def test_zuruecksetzen_entfernt_den_eintrag() -> None:
    _ok, originale, _ = _erweitern()
    _zuruecksetzen(originale)
    assert KLASSE not in hardware._DEVICES


def test_urzustand_ueberlebt_gescheitertes_setup() -> None:
    """Scheitert ein Setup ohne Entladen, gilt beim nächsten Versuch nicht das erweiterte Profil als Urzustand."""
    args = (KLASSE, ERWEITERUNGEN[KLASSE], STATIONSAKTIONEN[KLASSE], _URZUSTAENDE)
    _erweitere(*args, {})  # erster Versuch, danach SETUP_ERROR ohne async_unload_entry
    _erweitere(*args, {})  # zweiter Versuch findet das erweiterte Profil vor
    _zuruecksetzen(_URZUSTAENDE)
    assert KLASSE not in hardware._DEVICES
    assert _URZUSTAENDE == {}


def test_ueberschriebenes_profil_wird_wiederhergestellt() -> None:
    _ok, _originale, erweitert = _erweitern()
    # Ecovacs schreibt nach seinem Import das Original hinein (Wettlauf beim Start).
    hardware._DEVICES[KLASSE] = dataclasses.replace(erweitert[KLASSE])
    assert _wiederherstellen(erweitert) == [KLASSE]
    assert hardware._DEVICES[KLASSE] is erweitert[KLASSE]
    assert _wiederherstellen(erweitert) == []


async def test_bibliothek_liefert_das_ergaenzte_profil() -> None:
    """Derselbe Weg wie Ecovacs: schlägt fehl, sobald deebot-client den Zwischenspeicher umbaut."""
    _ok, _originale, erweitert = _erweitern()
    assert await hardware.get_static_device_info(KLASSE) is erweitert[KLASSE]
    assert await _nicht_ausgeliefert(erweitert) == []


async def test_toter_zwischenspeicher_wird_erkannt() -> None:
    """Liest die Bibliothek einen anderen Zwischenspeicher, darf der Eingriff nicht still scheitern."""
    _ok, _originale, erweitert = _erweitern()
    with patch.object(hardware, "_DEVICES", {}):
        assert await _nicht_ausgeliefert(erweitert) == [KLASSE]


async def test_umbenannte_abfrage_wird_erkannt(monkeypatch: pytest.MonkeyPatch) -> None:
    """Benennt deebot-client get_static_device_info um, muss die Warnung trotzdem kommen."""
    _ok, _originale, erweitert = _erweitern()
    monkeypatch.delattr(hardware, "get_static_device_info")
    assert await _nicht_ausgeliefert(erweitert) == [KLASSE]


async def test_synchrone_abfrage_blockiert_die_loop_nicht() -> None:
    """Eine kuenftig synchrone get_static_device_info importiert womoeglich - nie in der Loop."""
    _ok, _originale, erweitert = _erweitern()
    loop_faden = threading.get_ident()
    faeden: list[int] = []

    def synchron(klasse: str) -> object:
        faeden.append(threading.get_ident())
        return hardware._DEVICES.get(klasse)

    with patch.object(hardware, "get_static_device_info", synchron):
        assert await _nicht_ausgeliefert(erweitert) == []
        hardware._DEVICES[KLASSE] = dataclasses.replace(erweitert[KLASSE])
        assert await _nicht_ausgeliefert(erweitert) == [KLASSE]
    assert len(faeden) == 2
    assert loop_faden not in faeden


def test_ohne_zwischenspeicher() -> None:
    with patch.object(hardware, "_DEVICES", None):
        ok, meldung, neu_laden = _erweitere(KLASSE, ("DUST_BAG",), (), {}, {})
    assert not ok and not neu_laden and "_DEVICES" in meldung


async def test_einrichten_und_entfernen(hass: HomeAssistant) -> None:
    eintrag = MockConfigEntry(domain=DOMAIN, data={})
    eintrag.add_to_hass(hass)
    assert await hass.config_entries.async_setup(eintrag.entry_id)
    await hass.async_block_till_done()
    assert LifeSpan.DUST_BAG in hardware._DEVICES[KLASSE].capabilities.life_span.types
    assert await hass.config_entries.async_remove(eintrag.entry_id)
    await hass.async_block_till_done()
    assert KLASSE not in hardware._DEVICES


async def test_neuladen_wird_nur_eingeplant(hass: HomeAssistant) -> None:
    """Ein scheiterndes Neuladen des Ecovacs-Eintrags darf das eigene Setup nicht mitreißen."""
    ecovacs = MockConfigEntry(domain="ecovacs", data={}, state=ConfigEntryState.LOADED)
    ecovacs.add_to_hass(hass)
    # Profil schon aufgelöst: Ecovacs war schneller, ein Neuladen ist fällig.
    hardware._DEVICES[KLASSE] = importlib.import_module(f"deebot_client.hardware.{KLASSE}").get_device_info()
    vorher = hardware._DEVICES[KLASSE]
    eintrag = MockConfigEntry(domain=DOMAIN, data={})
    eintrag.add_to_hass(hass)
    with (
        patch.object(hass.config_entries, "async_reload", side_effect=OperationNotAllowed) as neu_laden,
        patch.object(hass.config_entries, "async_schedule_reload") as einplanen,
    ):
        assert await hass.config_entries.async_setup(eintrag.entry_id)
        await hass.async_block_till_done()
        assert eintrag.state is ConfigEntryState.LOADED
        einplanen.assert_called_with(ecovacs.entry_id)
        neu_laden.assert_not_called()
        assert await hass.config_entries.async_remove(eintrag.entry_id)
        await hass.async_block_till_done()
    assert hardware._DEVICES[KLASSE] is vorher
    # Die Testhilfe entlädt beim Aufräumen jeden geladenen Eintrag und importierte dafür das echte
    # ecovacs samt py-sucks, das hier nicht installiert ist.
    ecovacs.mock_state(hass, ConfigEntryState.NOT_LOADED)


async def test_urzustand_nach_gescheitertem_setup(hass: HomeAssistant) -> None:
    """Nach einem gescheiterten Setup stellt das Entfernen trotzdem das echte Original her."""
    ecovacs = MockConfigEntry(domain="ecovacs", data={}, state=ConfigEntryState.LOADED)
    ecovacs.add_to_hass(hass)
    hardware._DEVICES[KLASSE] = importlib.import_module(f"deebot_client.hardware.{KLASSE}").get_device_info()
    vorher = hardware._DEVICES[KLASSE]
    erster = MockConfigEntry(domain=DOMAIN, data={})
    erster.add_to_hass(hass)
    with patch.object(hass.config_entries, "async_schedule_reload", side_effect=RuntimeError):
        assert not await hass.config_entries.async_setup(erster.entry_id)
    assert erster.state is ConfigEntryState.SETUP_ERROR
    assert await hass.config_entries.async_remove(erster.entry_id)
    zweiter = MockConfigEntry(domain=DOMAIN, data={})
    zweiter.add_to_hass(hass)
    with patch.object(hass.config_entries, "async_schedule_reload"):
        assert await hass.config_entries.async_setup(zweiter.entry_id)
        assert LifeSpan.DUST_BAG in hardware._DEVICES[KLASSE].capabilities.life_span.types
        assert await hass.config_entries.async_remove(zweiter.entry_id)
        await hass.async_block_till_done()
    assert hardware._DEVICES[KLASSE] is vorher
    ecovacs.mock_state(hass, ConfigEntryState.NOT_LOADED)


async def test_warnung_wenn_der_eingriff_nicht_greift(hass: HomeAssistant, caplog: pytest.LogCaptureFixture) -> None:
    eintrag = MockConfigEntry(domain=DOMAIN, data={})
    eintrag.add_to_hass(hass)
    with patch.object(hardware, "get_static_device_info", AsyncMock(return_value=None)):
        assert await hass.config_entries.async_setup(eintrag.entry_id)
        await hass.async_block_till_done()
    assert f"deebot-client liefert fuer {KLASSE} nicht das ergaenzte Profil" in caplog.text
    assert await hass.config_entries.async_remove(eintrag.entry_id)
    await hass.async_block_till_done()
