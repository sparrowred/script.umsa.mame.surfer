"""MARP search and downloads.

Idea: https://replay.marpirc.net/txt/scores3.htm lists all MAME arcade sets
with replays, also scores and players (only the first 3).
"""

import contextlib
import os
import shutil
from io import BytesIO
from re import findall, fullmatch, search
from urllib.parse import urlencode
from zipfile import ZipFile

from .http_fetch import open_url

MARP_URL = "https://replay.marpirc.net"


def marp_search(short_name='', long_name='', version='', first_rank=1, last_rank=999,
                exact=False):
    """Search the MARP site for MAME input recordings.

    Posts the search form of ``index.cgi`` twice: the table output gives the
    download links, the text output (``no_table``) the scores; the regexes
    depend on that page layout. Network errors propagate.

    ``short`` is a regex substring on the site; ``exact`` sends
    ``^<short_name>$`` so that only that set matches. ``highest_pos`` is the
    first and ``per_game`` the last rank of the window (ranks 6 to 10 are
    ``6`` and ``10``; a last rank below the first gives nothing). Rows come
    back sorted by rank.

    Returns:
        One dict per recording with ``set_name``, ``gamename``, ``rank``,
        ``points``, ``player``, ``percentage``, ``download`` (zip URI) and
        ``version`` (MAME version).

    Raises:
        ValueError: the table and the text output have a different number of
            rows, or ``exact`` is set and ``short_name`` has characters other
            than ``[a-z0-9_]``.

    Search URL and form, as sent by the MARP site::

        http://replay.marpirc.net/index.cgi?mode=search&table=on&omit_search=yes
        "short=&long=&player=&player_pre=&version=194&orig_version=&desc=&highest_pos=1&per_game=3&
        per_table=25&maxlines=100&pic_mode=0&tourn=0&date_switch=none&date_day=0&date_month=0&
        date_year=0&score=with&clone=wild&sort=short&mode=search&link_score_to_edit="

    Form parameters::

        short = ''
        long = ''
        version = ''
        highest_pos = 1
        per_game = 3
        per_table = 25
        maxlines = 100
        pic_mode = 0
        tourn = 0
        score = 'with' # confirmed, unconfirmed, without, all
        clone = 'wild' # no, yes
        sort = 'short'

    One result row of the table output::

        <TR ALIGN=CENTER><TD></TD><TD><FONT SIZE=+1>2</FONT><FONT SIZE=-1>nd</FONT><BR><BR>
        <FONT SIZE=-1>&nbsp;clone&nbsp;of&nbsp;<BR><a target="_top" href="/r/baddudes"
        onMouseOver="window.status='List Scores for baddudes'; return true">baddudes</a></FONT></TD>
        <TD>Dragonninja (Japan)<BR>(<a target="_top" href="/r/drgninja"
        onMouseOver="window.status='List Scores for drgninja'; return true">drgninja</a>)</TD><TD>
        <A HREF='/index.cgi?mode=search&player=^Jarl$&highest_pos=1&per_game=100&show_betters=1
         &table=on&tourn=0&maxlines=999'
        onMouseOver="window.status='List Recordings by Player'; return true">
        Jarl</A></TD><TD>28 Feb 18<BR>12:23:16</TD><TD>340,600</TD><TD>
        <A HREF='/inp/3/c/d/jrl_drgninja_340600_wolf195.zip'
         onMouseOver="window.status='Download Recording'; return true">wolf195</A>
        <BR> <A HREF='https://github.com/mahlemiut/wolfmame/releases/tag/wolf195'
        onMouseOver="window.status='Download wolf195'; return true">get MAME</A></TD></TR>
    """

    if exact:
        if not fullmatch(r'[a-z0-9_]+', short_name):
            raise ValueError(f"not a set name: {short_name!r}")
        short_name = f"^{short_name}$"
    parg = {
        "short" : short_name,
        "long" : long_name,
        "version" : str(version),
        "highest_pos" : str(first_rank),
        "per_game" : str(last_rank),
        "per_table" : "999",
        "maxlines" : "999",
        "pic_mode" : "0",
        "tourn" : "0",
        "date_switch" : "none",
        "score" : "with",
        "clone" : "wild",
        "sort" : "short",
        "mode" : "search"
    }
    with open_url(
        f'{MARP_URL}/index.cgi',
        data=urlencode(parg).encode('utf-8'), timeout=10) as req:
        # Matches: user_set_score_version.zip, version.
        dl_ver = findall(
            r'<A HREF=\'(\/inp\/.*?\.zip)\' onMouseOver=".*?">(.*?)</A>',
            req.read().decode('utf-8', errors='ignore'))

    parg['no_table'] = "on"
    with open_url(
        f'{MARP_URL}/index.cgi',
        data=urlencode(parg).encode('utf-8'), timeout=10) as req:
        # Matches: cadashs (Cadash (Spain, version 1)) #1st : 116155 Jarl (100%)
        info = findall(
            r'<LI>\n(.*?) \((.*)\) #(.*?) : (.*?) (.*?) \((.*)\)\n',
            req.read().decode('utf-8', errors='ignore'))

    if len(info) != len(dl_ver):
        raise ValueError(
            f"MARP result lists differ: {len(info)} score rows, "
            f"{len(dl_ver)} download links (short={short_name!r}, "
            f"long={long_name!r}, version={version!r})")

    ret = []
    for marp_info, (download, dl_version) in zip(info, dl_ver):
        set_name = marp_info[0]
        # set_name can be "*set" or "set-*".
        if set_name[0] == '*':
            set_name = set_name[1:]
        find_dash = set_name.find('-')
        if find_dash > 0:
            set_name = set_name[:find_dash]
        ret.append({
            'set_name': set_name,
            'gamename': marp_info[1],
            'rank': marp_info[2],
            'points': marp_info[3],
            'player': marp_info[4],
            'percentage': marp_info[5],
            'download': download,
            'version': dl_version
        })
    return ret


def marp_search_versions(first, last):
    """Return the MARP recordings made with a MAME version from ``first`` to ``last``.

    The site matches ``version`` as a substring of the recording's version
    (``wolf277``, ``mame289``) and knows no range, regex or comparison: one
    search per leading digits (``27`` and ``28`` for 270-289), then the rows
    are filtered by the number at the end of their version. Rows come back
    sorted by set name, each recording once. Network errors and the
    ``ValueError`` of :func:`marp_search` propagate.
    """

    prefixes = sorted({str(version)[:-1] for version in range(first, last + 1)})
    rows = {}
    for prefix in prefixes:
        for row in marp_search(version=prefix):
            number = search(r'(\d+)$', row['version'])
            if number and first <= int(number.group(1)) <= last:
                rows.setdefault(row['download'], row)
    return sorted(rows.values(), key=lambda row: row['set_name'])

def _extract_member(zip_obj, name, final):
    """Write the zip member ``name`` to ``final`` through a ``.part`` file.

    The part file is replaced atomically, so an interrupted write never
    leaves a truncated file under the final name. It is removed on failure.
    """

    part = final + ".part"
    try:
        with zip_obj.open(name) as source, open(part, "wb") as target:
            shutil.copyfileobj(source, target)
        os.replace(part, final)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(part)
        raise


def marp_download(zip_url, path):
    """Return the ``.inp`` name of a MARP recording, downloaded into ``path`` if missing.

    Only the first ``.inp`` of the zip is extracted.

    Raises:
        ValueError: the downloaded zip holds no ``.inp`` file.
        URLError, BadZipFile: network and zip errors propagate.
        OSError: the recording could not be written.
    """

    inp_name = os.path.split(zip_url)[1].replace('.zip', '.inp')
    if not os.path.isfile(os.path.join(path, inp_name)):
        with open_url(f"{MARP_URL}{zip_url}", timeout=30) as response:
            archive_data = response.read()
        extracted = False
        with BytesIO(archive_data) as buffer, ZipFile(buffer) as zip_obj:
            for name in zip_obj.namelist():
                if not name.endswith('/') and name.lower().endswith('.inp'):
                    _extract_member(zip_obj, name, os.path.join(path, inp_name))
                    extracted = True
                    break
        if not extracted:
            raise ValueError(f"MARP recording {zip_url!r} has no .inp file")
    return inp_name
