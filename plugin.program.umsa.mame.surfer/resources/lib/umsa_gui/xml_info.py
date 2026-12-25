"""The "XML info" entry of the text list: the XML of the shown set, readable.

A click reads the software entry of ``hash/<swl>.xml`` or the machine of MAME
(``mame -listxml <set>``, else ``mame.xml`` of a hash folder) behind a progress
dialog and opens it in the text viewer, laid out like a History entry. Nothing
is read while a set is displayed.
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
_CR = '[CR]'


@dataclass
class XmlInfoCtx:
    """What the XML info entry needs from the window.

    Attributes:
        services: ``dialog``, ``emulation`` (``mame_ini``) and ``abort_wait``.
        software: ``actset``.
        settings: The MAME executable and its working directory.
    """

    services: object = None
    software: object = None
    settings: object = None


def fill(ctx, list_item):
    """Fill the XML info entry ``list_item`` for the shown set.

    Returns ``False`` when the entry holds its text (filled before or now):
    the caller then opens the text viewer. ``True`` when the click ends here:
    a cancel is silent, a failure is reported to the user and leaves the
    entry unfilled.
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
    return False


def _read(ctx, swl, name, is_cancelled):
    """Return the machine element or the ``Software`` of a set, ``None`` when no XML has it.

    Runs in the worker thread of ``call_with_progress``.
    """

    hash_paths = ctx.services.emulation.mame_ini.get('hashpath', [])
    if swl == 'mame':
        return read_machine_element(
            name, hash_paths, ctx.settings.paths.mame_exe, ctx.settings.paths.mame_working_dir, is_cancelled)
    hash_file = swl_xml.find_hash_file(hash_paths, swl)
    return swl_xml.load_software(hash_file, name) if hash_file else None


def _heading(label):
    return f"- {label.upper()} -"


def _field(label, value):
    return [tr(S.XML_ENTRY_LINE, label, value)] if value else []


def _section(label, rows):
    """Return the heading ``label`` and its ``rows`` as one block, nothing for no rows."""

    return [_CR.join([_heading(label), *rows])] if rows else []


def _default(name, is_default):
    """Return ``name``, marked as the default when ``is_default``."""

    return tr(S.XML_DEFAULT_MARK, name) if is_default else name


def _name_line(name, year, company):
    """Return ``<name> (c) <year> <company>`` with the parts that exist."""

    rest = ' '.join(part for part in (year, company) if part)
    return tr(S.DAT_NAME_LINE, name, rest) if rest else name


def _kib(size):
    return f"{round(size / 1024, 1):g}"


def _to_int(text):
    try:
        return int(text)
    except (TypeError, ValueError):
        return 0


def _join(blocks):
    """Join the blocks with one empty line between them."""

    return (_CR + _CR).join(block for block in blocks if block)


def software_text(software):
    """Return the Kodi text of a software-list entry (``swl_xml.Software``)."""

    head = [_name_line(software.description, software.year, software.publisher)]
    head += _field(tr(S.XML_PARENT), software.cloneof)
    head += _field(tr(S.XML_SUPPORTED), software.supported)
    blocks = [_CR.join(head)]
    if software.notes:
        blocks.append(_CR.join([_heading(tr(S.XML_NOTES)), kodi_lines(software.notes)]))
    blocks += _section(tr(S.XML_INFO), [
        tr(S.XML_ENTRY_LINE, k, v) for k, v in software.info.items()])
    blocks += _section(tr(S.XML_SHARED_FEATURES), [
        tr(S.XML_ENTRY_LINE, k, v) for k, v in software.sharedfeat.items()])
    for part in software.parts:
        rows = [tr(S.XML_ENTRY_LINE, k, v) for k, v in part.features.items()]
        for area in part.dataareas:
            rows.append(tr(S.XML_DATA_AREA, area.name, area.size))
            rows += [_INDENT + _software_rom(rom) for rom in area.roms]
        for disk_area in part.diskareas:
            rows += [tr(S.XML_DISK_LINE, disk.name, disk.sha1 or '-')
                     for disk in disk_area.disks]
        blocks += _section(tr(S.XML_PART, part.name, part.interface), rows)
    return _join(blocks)


def kodi_lines(text):
    """Return a multi-line XML text with Kodi line breaks, lines stripped."""

    return _CR.join(line.strip() for line in text.splitlines() if line.strip())


def _software_rom(rom):
    text = tr(S.XML_SOFTWARE_ROM_LINE, rom.name or '-', rom.size, _kib(rom.size),
              (rom.crc or '-'), (rom.sha1 or '-'), hex(rom.offset))
    if rom.loadflag:
        text += tr(S.XML_LOAD_FLAG, rom.loadflag)
    return text


def _machine_type(machine):
    """Return the kinds of a machine that is no plain runnable one, ``''`` for a plain one."""

    kinds = [tr(string_id) for attribute, value, string_id in (
        ('isbios', 'yes', S.XML_TYPE_BIOS),
        ('isdevice', 'yes', S.XML_TYPE_DEVICE),
        ('ismechanical', 'yes', S.XML_TYPE_MECHANICAL),
        ('runnable', 'no', S.XML_TYPE_NOT_RUNNABLE),
    ) if machine.get(attribute) == value]
    return ', '.join(kinds)


def machine_text(machine):
    """Return the Kodi text of a MAME ``<machine>`` element."""

    head = [_name_line(machine.findtext('description') or machine.get('name', ''),
                       machine.findtext('year') or '', machine.findtext('manufacturer') or '')]
    head += _field(tr(S.XML_TYPE), _machine_type(machine))
    head += _field(tr(S.XML_PARENT), machine.get('cloneof'))
    head += _field(tr(S.XML_ROM_PARENT), machine.get('romof'))
    head += _field(tr(S.XML_SAMPLE_OF), machine.get('sampleof'))
    head += _field(tr(S.XML_SOURCE_FILE), machine.get('sourcefile'))
    blocks = [_CR.join(head)]
    for driver in machine.findall('driver'):
        blocks += _section(tr(S.XML_DRIVER), [
            tr(S.XML_ENTRY_LINE, k, v) for k, v in driver.attrib.items() if v not in ('', 'no')])
    blocks += _section(tr(S.XML_FEATURES), [
        tr(S.XML_ENTRY_LINE, f.get('type', ''), f.get('status') or f.get('overall') or '-')
        for f in machine.findall('feature')])
    blocks += _section(tr(S.XML_RAM_OPTIONS), [
        _default(_ram_size(ram), ram.get('default') == 'yes')
        for ram in machine.findall('ramoption')])
    blocks += _section(tr(S.XML_BIOS_SETS), [
        _default(tr(S.XML_ENTRY_LINE, bios.get('name', ''), bios.get('description', '')),
                 bios.get('default') == 'yes')
        for bios in machine.findall('biosset')])
    blocks += _section(tr(S.XML_DISPLAY), [
        tr(S.XML_DISPLAY_LINE, d.get('type', ''), d.get('rotate', '0'),
           d.get('width', '-'), d.get('height', '-'), d.get('refresh', '-'))
        for d in machine.findall('display')])
    blocks += _section(tr(S.XML_SOUND), [
        tr(S.XML_SOUND_LINE, s.get('channels', '0')) for s in machine.findall('sound')])
    blocks += _section(tr(S.XML_CHIPS), [_chip(chip) for chip in machine.findall('chip')])
    blocks += _section(tr(S.XML_INPUT), _input_rows(machine))
    blocks += _section(tr(S.XML_DIPSWITCHES), [
        tr(S.XML_DIP_LINE, dip.get('name', ''), _setting_default(dip, 'dipvalue'))
        for dip in machine.findall('dipswitch')])
    blocks += _section(tr(S.XML_CONFIGURATIONS), [
        tr(S.XML_ENTRY_LINE, conf.get('name', ''), _setting_default(conf, 'confsetting'))
        for conf in machine.findall('configuration')])
    blocks += _section(tr(S.XML_ADJUSTERS), [
        tr(S.XML_ENTRY_LINE, adj.get('name', ''), adj.get('default', '-'))
        for adj in machine.findall('adjuster')])
    blocks += _section(tr(S.XML_SLOTS), [_slot(slot) for slot in machine.findall('slot')])
    blocks += _section(tr(S.XML_MEDIA), [
        _media(device, instance)
        for device in machine.findall('device') for instance in device.findall('instance')])
    blocks += _section(tr(S.XML_SOFTWARE_LISTS), [
        _software_list(swl) for swl in machine.findall('softwarelist')])
    blocks += _section(tr(S.XML_SAMPLES), [
        sample.get('name', '') for sample in machine.findall('sample')])
    blocks += _section(tr(S.XML_ROMS), [_machine_rom(rom) for rom in machine.findall('rom')])
    blocks += _section(tr(S.XML_DISKS), [
        tr(S.XML_DISK_LINE, disk.get('name', ''), disk.get('sha1') or '-')
        for disk in machine.findall('disk')])
    blocks += _section(tr(S.XML_DEVICE_REFS), [
        ref.get('name', '') for ref in machine.findall('device_ref')])
    return _join(blocks)


def _ram_size(ram):
    """Return the size of a ``<ramoption>``: its name (``64K``), else its byte count."""

    return ram.get('name') or (ram.text or '').strip()


def _chip(chip):
    name, kind, clock = chip.get('name', ''), chip.get('type', ''), _to_int(chip.get('clock'))
    text = (tr(S.XML_CHIP_LINE, name, kind, f"{clock / 1e6:g}") if clock
            else tr(S.XML_CHIP_NO_CLOCK, name, kind))
    tag = chip.get('tag')
    return tr(S.XML_ENTRY_LINE, tag, text) if tag else text


def _input_rows(machine):
    rows = []
    for node in machine.findall('input'):
        controls = node.findall('control')
        buttons = max([_to_int(c.get('buttons')) for c in controls], default=0)
        rows.append(tr(S.XML_INPUT_LINE, node.get('players', '0'), buttons))
        rows += [_INDENT + tr(S.XML_CONTROL_LINE, c.get('type', ''), c.get('player', '-'),
                              c.get('buttons', '-'), c.get('ways', '-')) for c in controls]
    return rows


def _setting_default(element, tag):
    """Return the name of the default ``tag`` child (``dipvalue``, ``confsetting``), else ``-``."""

    for value in element.findall(tag):
        if value.get('default') == 'yes':
            return value.get('name', '')
    return '-'


def _slot(slot):
    """Return ``<slot>: <option>, <option> (default), ...``; the slot name alone without options."""

    options = [_default(option.get('name', ''), option.get('default') == 'yes')
               for option in slot.findall('slotoption')]
    name = slot.get('name', '')
    return tr(S.XML_ENTRY_LINE, name, ', '.join(options)) if options else name


def _media(device, instance):
    """Return ``<type>: <instance> (<brief>)`` and the file extensions of the device."""

    name = instance.get('name', '')
    if instance.get('briefname'):
        name = f"{name} ({instance.get('briefname')})"
    text = tr(S.XML_MEDIA_LINE, device.get('type', ''), name)
    extensions = [ext.get('name', '') for ext in device.findall('extension')]
    if extensions:
        text += tr(S.XML_EXTENSIONS, ', '.join(extensions))
    return text


def _software_list(swl):
    text = tr(S.XML_SOFTWARE_LIST_LINE, swl.get('name', ''), swl.get('status', ''))
    if swl.get('filter'):
        text += tr(S.XML_FILTER, swl.get('filter'))
    return text


def _machine_rom(rom):
    size = _to_int(rom.get('size'))
    return tr(S.XML_MACHINE_ROM_LINE, rom.get('name', ''), size, _kib(size),
              rom.get('crc') or '-', rom.get('sha1') or '-',
              rom.get('region') or '-', rom.get('status') or '-')
