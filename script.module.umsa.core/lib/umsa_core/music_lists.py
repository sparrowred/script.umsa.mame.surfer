"""The software lists whose sets are music, not machines."""

VGMPLAY_LIST = 'vgmplay'
SPCSETS_LIST = 'snes_spcsets'
MUSIC_LISTS = (VGMPLAY_LIST, SPCSETS_LIST)


def visible_machines(machines, pos_machine, pos_set, show_music):
    """Return ``(machines, pos_machine, pos_set)`` without the hidden music sets.

    Takes the machines and the selection of ``SoftwareDetails.get_all_for_software``.
    With ``show_music`` (setting ``vgm_show_machine_list``) nothing is hidden. A
    selected set that is hidden moves the selection to the first visible set; a
    software with only music sets keeps showing them.
    """

    if show_music:
        return machines, pos_machine, pos_set
    selected = machines[pos_machine][pos_set]
    visible = []
    selection = (0, 0)
    for machine in machines:
        sets = [set_info for set_info in machine if set_info['swl_name'] not in MUSIC_LISTS]
        if not sets:
            continue
        for index, set_info in enumerate(sets):
            if set_info is selected:
                selection = (len(visible), index)
        visible.append(sets)
    if not visible:
        return machines, pos_machine, pos_set
    return (visible, *selection)
