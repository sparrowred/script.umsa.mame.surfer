"""The "XML info" entry of the text list: the XML of the shown set, readable.

A click reads the software entry of ``hash/<swl>.xml`` or the machine of MAME
(``mame -listxml <set>``, else ``mame.xml`` of a hash folder) behind a progress
dialog and shows it as text. Nothing is read while a set is displayed.
"""

import threading
import traceback
from dataclasses import dataclass

import xbmc
from umsa_core import swl_xml
from umsa_core.abort import ShutdownRequested
from umsa_core.background_call import CallCancelled
from umsa_core.mame_xml import read_machine_element

from . import error_notify, progress_call
from . import strings as S
from .constants import TEXTLIST_FILLED_PROPERTY
from .strings import tr

_INDENT = '  '


@dataclass
class XmlInfoCtx:
    """What the XML info entry needs from the window.

    Attributes:
        services: ``dialog``, ``emulation`` (``mame_ini``) and ``abort_wait``.
        software: ``actset``.
        settings: ``mame_exe`` and ``mame_dir``.
    """

    services: object = None
    software: object = None
    settings: object = None


def fill(ctx, list_item):
    """Fill the XML info entry ``list_item`` for the shown set.

    Returns ``False`` when the entry is filled already (the caller then opens
    the text viewer), ``True`` when the click was handled here. A cancel is
    silent, a failure is reported to the user and leaves the entry unfilled.
    """

    if list_item.getProperty(TEXTLIST_FILLED_PROPERTY):
        return False
    actset = ctx.software.actset
    stop = threading.Event()
    try:
        data = progress_call.call_with_progress(
            ctx.services, S.TEXTLIST_XML_INFO, S.XML_INFO_READING,
            lambda: _read(ctx, actset['swl_name'], actset['name'], stop.is_set))
    except (CallCancelled, ShutdownRequested):
        stop.set()
        xbmc.log("UMSA gui: XML info cancelled", xbmc.LOGDEBUG)
        return True
    except Exception as error:  # noqa: BLE001 - reported to the user
        stop.set()
        xbmc.log(f"UMSA gui: XML info failed: {error}\n{traceback.format_exc()}",
                 xbmc.LOGERROR)
        error_notify.notify_error(ctx.services.dialog, S.XML_INFO_FAILED, error=error)
        return True
    if data is None:
        text = tr(S.XML_INFO_NONE)
    elif actset['swl_name'] == 'mame':
        text = machine_text(data)
    else:
        text = software_text(data)
    list_item.setProperty('text', text)
    list_item.setProperty(TEXTLIST_FILLED_PROPERTY, '1')
    return True


def _read(ctx, swl, name, is_cancelled):
    """Return the machine element or the ``Software`` of a set, ``None`` when no XML has it.

    Runs in the worker thread of ``call_with_progress``.
    """

    hash_paths = ctx.services.emulation.mame_ini.get('hashpath', [])
    if swl == 'mame':
        return read_machine_element(
            name, hash_paths, ctx.settings.mame_exe, ctx.settings.mame_dir, is_cancelled)
    hash_file = swl_xml.find_hash_file(hash_paths, swl)
    return swl_xml.load_software(hash_file, name) if hash_file else None


def _heading(label):
    return f"[B]{label}[/B]"


def _field(label, value):
    return [f"[B]{label}:[/B] {value}"] if value else []


def _section(label, rows):
    """Return the heading ``label`` and the indented ``rows``, nothing for no rows."""

    return [_heading(label)] + [_INDENT + row for row in rows] if rows else []


def _kib(size):
    return f"{round(size / 1024, 1):g}"


def _to_int(text):
    try:
        return int(text)
    except (TypeError, ValueError):
        return 0


def software_text(software):
    """Return the Kodi text of a software-list entry (``swl_xml.Software``)."""

    lines = [_heading(software.description)]
    lines += _field(tr(S.XML_YEAR), software.year)
    lines += _field(tr(S.XML_PUBLISHER), software.publisher)
    lines += _field(tr(S.XML_PARENT), software.cloneof)
    lines += _section(tr(S.XML_INFO), [f"{k}: {v}" for k, v in software.info.items()])
    lines += _section(
        tr(S.XML_SHARED_FEATURES), [f"{k}: {v}" for k, v in software.sharedfeat.items()])
    for part in software.parts:
        rows = [f"{k}: {v}" for k, v in part.features.items()]
        for area in part.dataareas:
            rows.append(tr(S.XML_DATA_AREA, area.name, area.size))
            rows += [_INDENT + _software_rom(rom) for rom in area.roms]
        for disk_area in part.diskareas:
            rows += [tr(S.XML_DISK_LINE, disk.name, disk.sha1 or '-')
                     for disk in disk_area.disks]
        lines += _section(tr(S.XML_PART, part.name, part.interface), rows)
    return '[CR]'.join(lines)


def _software_rom(rom):
    text = tr(S.XML_SOFTWARE_ROM_LINE, rom.name or '-', rom.size, _kib(rom.size),
              (rom.crc or '-'), (rom.sha1 or '-'), hex(rom.offset))
    if rom.loadflag:
        text += tr(S.XML_LOAD_FLAG, rom.loadflag)
    return text


def machine_text(machine):
    """Return the Kodi text of a MAME ``<machine>`` element."""

    lines = [_heading(machine.findtext('description') or machine.get('name', ''))]
    lines += _field(tr(S.XML_YEAR), machine.findtext('year'))
    lines += _field(tr(S.XML_MANUFACTURER), machine.findtext('manufacturer'))
    lines += _field(tr(S.XML_PARENT), machine.get('cloneof'))
    lines += _field(tr(S.XML_ROM_PARENT), machine.get('romof'))
    lines += _field(tr(S.XML_SOURCE_FILE), machine.get('sourcefile'))
    for driver in machine.findall('driver'):
        lines += _section(tr(S.XML_DRIVER), [f"{k}: {v}" for k, v in driver.attrib.items()
                                             if v not in ('', 'no')])
    lines += _section(tr(S.XML_DISPLAY), [
        tr(S.XML_DISPLAY_LINE, d.get('type', ''), d.get('rotate', '0'),
           d.get('width', '-'), d.get('height', '-'), d.get('refresh', '-'))
        for d in machine.findall('display')])
    lines += _section(tr(S.XML_SOUND), [
        tr(S.XML_SOUND_LINE, s.get('channels', '0')) for s in machine.findall('sound')])
    lines += _section(tr(S.XML_CHIPS), [_chip(chip) for chip in machine.findall('chip')])
    lines += _section(tr(S.XML_INPUT), _input_rows(machine))
    lines += _section(tr(S.XML_DIPSWITCHES), [
        tr(S.XML_DIP_LINE, dip.get('name', ''), _dip_default(dip))
        for dip in machine.findall('dipswitch')])
    lines += _section(tr(S.XML_SLOTS), [s.get('name', '') for s in machine.findall('slot')])
    lines += _section(tr(S.XML_MEDIA), [
        tr(S.XML_MEDIA_LINE, device.get('type', ''), instance.get('name', ''))
        for device in machine.findall('device') for instance in device.findall('instance')])
    lines += _section(tr(S.XML_SOFTWARE_LISTS), [
        tr(S.XML_SOFTWARE_LIST_LINE, swl.get('name', ''), swl.get('status', ''))
        for swl in machine.findall('softwarelist')])
    lines += _section(tr(S.XML_ROMS), [_machine_rom(rom) for rom in machine.findall('rom')])
    lines += _section(tr(S.XML_DISKS), [
        tr(S.XML_DISK_LINE, disk.get('name', ''), disk.get('sha1') or '-')
        for disk in machine.findall('disk')])
    lines += _section(tr(S.XML_DEVICE_REFS), [
        ref.get('name', '') for ref in machine.findall('device_ref')])
    return '[CR]'.join(lines)


def _chip(chip):
    name, kind, clock = chip.get('name', ''), chip.get('type', ''), _to_int(chip.get('clock'))
    if clock:
        return tr(S.XML_CHIP_LINE, name, kind, f"{clock / 1e6:g}")
    return tr(S.XML_CHIP_NO_CLOCK, name, kind)


def _input_rows(machine):
    rows = []
    for node in machine.findall('input'):
        controls = node.findall('control')
        buttons = max([_to_int(c.get('buttons')) for c in controls], default=0)
        rows.append(tr(S.XML_INPUT_LINE, node.get('players', '0'), buttons))
        rows += [tr(S.XML_CONTROL_LINE, c.get('type', ''), c.get('player', '-'),
                    c.get('buttons', '-'), c.get('ways', '-')) for c in controls]
    return rows


def _dip_default(dip):
    for value in dip.findall('dipvalue'):
        if value.get('default') == 'yes':
            return value.get('name', '')
    return '-'


def _machine_rom(rom):
    size = _to_int(rom.get('size'))
    return tr(S.XML_MACHINE_ROM_LINE, rom.get('name', ''), size, _kib(size),
              rom.get('crc') or '-', rom.get('sha1') or '-',
              rom.get('region') or '-', rom.get('status') or '-')
