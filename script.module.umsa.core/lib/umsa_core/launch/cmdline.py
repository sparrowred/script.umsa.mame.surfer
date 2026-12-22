"""Command-line options for a MAME run.

:func:`create_cmdline` is the pure assembly; :func:`get_cmd_line_options`
reads the parts and the shared features from the software-list XML and the
media devices from the machine index.
"""


from ..logging import log
from ..swl_xml import find_hash_file, load_software


class MissingXmlData(Exception):
    """Raised when a start needs a hash file or the machine index that is not there.

    Attributes:
        kind: ``'hash'`` (hash file or the set in it) or ``'index'`` (machine index).
        name: What is missing, for the log.
    """

    def __init__(self, kind, name):
        super().__init__(f'{kind} missing: {name}')
        self.kind = kind
        self.name = name


def _parts(software):
    """Return ``(part name, interface)`` of a software entry, ordered by part name."""

    return sorted((part.name, part.interface) for part in software.parts)


def create_cmdline(parts, devices, setname):
    """Return ``(cmd_options, first_device)`` for a software-list item in MAME.

    The first device with an interface of one of the ``parts`` wins;
    ``([], None)`` when nothing matches. ``parts`` is not changed.
    """

    cmd_options = []
    first_device = None

    hit = False
    parts_list = list(parts)
    for device in devices:
        for interface in device[1].split(','):
            for part in parts_list:
                if interface == part[1]:
                    hit = True
                    cmd_options.extend(
                        [
                            f'-{device[0]}',
                            f'{setname}:{part[0]}',
                        ]
                    )
                    if not first_device:
                        first_device = device[0]
                    break
            if hit:
                break
        if hit:
            break

    if hit:
        return cmd_options, first_device
    else:
        return [], None


def get_cmd_line_options(games, index, hash_paths, set_name, machine_name, swl_name):
    """Return the MAME arguments for a software-list set.

    The parts and the ``requirement`` shared feature come from ``<swl_name>.xml``
    in ``hash_paths``, the media devices of ``machine_name`` from ``index`` (a
    :class:`umsa_core.dat_repository.DatRepository` of the machine index);
    ``games`` is the game repository for the hand-maintained swl options. An
    unknown software list has no extra options, a machine without media
    devices the plain command line (machine + set), and a required set that
    is not in its hash file is passed by its bare name.

    Raises:
        MissingXmlData: Without a machine index, a hash file of the list or
            the set in it.
    """

    # The swl options are maintained by hand: some software lists need a
    # device in a slot, e.g. so the machine supports hard disks.
    swlopt = games.get_swl_options(swl_name)
    if swlopt is None:
        log(f"UMSA database: get_cmd_line_options: unknown swl {swl_name!r}", level='debug')
    swl_options = swlopt[0].split() if swlopt and swlopt[0] else []

    if index is None:
        raise MissingXmlData('index', machine_name)
    hash_file = find_hash_file(hash_paths, swl_name)
    if hash_file is None:
        raise MissingXmlData('hash', f'{swl_name}.xml')
    software = load_software(hash_file, set_name)
    if software is None:
        raise MissingXmlData('hash', f'{swl_name}/{set_name}')

    _devices = index.get_mame_media(machine_name)

    _cmd_options, first_device = create_cmdline(
        _parts(software), _devices, set_name
    )

    more_options = []
    if _cmd_options:
        more_options += swl_options
        # A trailing device flag takes the set name when the index does not
        # know the device of the card; here the device and set follow anyway.
        if more_options and more_options[-1].startswith('-'):
            more_options.pop()

        _requirement = software.sharedfeat.get('requirement')
        if _requirement:
            # The requirement is normally "swl:set"; split at the first colon.
            if ':' in _requirement:
                _swl, _set = _requirement.split(':', 1)
            else:
                _set = _requirement
                _swl = None
            _required = None
            if _swl:
                log(f"UMSA database: get_cmd_line_options: set {_set}, swl {_swl}", level='debug')
                required_file = find_hash_file(hash_paths, _swl)
                if required_file:
                    _required = load_software(required_file, _set)
                if _required is None:
                    log("UMSA database: get_cmd_line_options: required set unknown, "
                        "passing its name", level='debug')
            if _required:
                _cmdopt = create_cmdline(_parts(_required), _devices, _set)[0]
                more_options += _cmdopt
            # Otherwise the required set goes right after the machine name;
            # MAME usually finds the right software list entry then.
            else:
                more_options += [_set]

        # With a known device, -statename keeps the save states per device.
        cmd_options = [machine_name, *more_options, *_cmd_options,
                       '-statename', f'%g/%d_{first_device}']

    elif swl_options:
        cmd_options = [machine_name, *swl_options, set_name]
    else:
        cmd_options = [machine_name, set_name]
    cmd_options.extend(['-snapname', f'{swl_name}/{set_name}/%i'])

    return cmd_options
