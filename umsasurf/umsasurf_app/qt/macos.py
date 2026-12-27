"""The name of the program in the menu bar of macOS. Standard library only."""

from __future__ import annotations

import sys

_CORE_FOUNDATION = '/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation'
_UTF8 = 0x08000100
_NAME_KEY = 'CFBundleName'


def name_menu_bar(name: str) -> str:
    """Show ``name`` in the menu bar of macOS, in "About" and in "Quit".

    Qt and macOS take the name from the application bundle, and that is the
    one of Python: its entry is replaced in the memory of this process. Call it
    before the ``QApplication``. Does nothing on other systems.

    Returns:
        Why the name could not be set, else ``''``.
    """

    if sys.platform != 'darwin':
        return ''
    try:
        _replace_bundle_name(name)
    except (OSError, AttributeError, LookupError) as error:
        return f'{error}'
    return ''


def _replace_bundle_name(name: str) -> None:
    """Write ``name`` into the information of the main bundle.

    Raises:
        OSError, AttributeError: CoreFoundation or one of its functions is missing.
        LookupError: The program has no bundle information.
    """

    import ctypes

    foundation = ctypes.CDLL(_CORE_FOUNDATION)

    def function(called: str, result, *arguments):
        found = getattr(foundation, called)
        found.restype, found.argtypes = result, arguments
        return found

    pointer = ctypes.c_void_p
    main_bundle = function('CFBundleGetMainBundle', pointer)
    string = function('CFStringCreateWithCString', pointer, pointer, ctypes.c_char_p, ctypes.c_uint32)
    value_of = function('CFDictionaryGetValue', pointer, pointer, pointer)
    set_value = function('CFDictionarySetValue', None, pointer, pointer, pointer)

    bundle, key = main_bundle(), string(None, _NAME_KEY.encode(), _UTF8)
    if not bundle:
        raise LookupError('no main bundle')
    # a localized name wins over the one of the bundle
    for getter in ('CFBundleGetLocalInfoDictionary', 'CFBundleGetInfoDictionary'):
        entries = function(getter, pointer, pointer)(bundle)
        if entries and value_of(entries, key):
            set_value(entries, key, string(None, name.encode(), _UTF8))
            return
    raise LookupError(f'no {_NAME_KEY} in the main bundle')
