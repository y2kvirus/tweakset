# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for Tweakset. Built by build.ps1:
#   python -m PyInstaller --noconfirm gamemode.spec
# One onedir folder, dist\Tweakset\, with three exes sharing _internal\:
#   Tweakset.exe         windowed GUI, asInvoker: it elevates itself
#                        (ensure_admin) so a declined UAC prompt gets an
#                        explanation instead of nothing. The logon task
#                        (HighestAvailable) and tweakset-cli (runas) start it
#                        elevated directly.
#   tweakset-cli.exe     console CLI, asInvoker (no UAC); talks to the running app
#                        over its command pipe and only elevates (by starting
#                        Tweakset.exe) when no instance is running.
#   TweaksetRestore.exe  console, requireAdministrator, no GUI libraries: reverts
#                        the journal when the app can't.
# upx=False everywhere, COLLECT included: a UPX-packed admin app that makes a
# scheduled task and a named pipe looks like malware to SmartScreen and
# antivirus heuristics. Each exe carries a version resource from
# gamemode/__init__.py.
import re
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules
from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                                                 VarFileInfo, VarStruct, VSVersionInfo)

VERSION = re.search(r'__version__\s*=\s*"([^"]+)"',
                    Path(SPECPATH, 'gamemode', '__init__.py').read_text(encoding='utf-8')).group(1)
_nums = tuple((int(n) for n in re.findall(r'\d+', VERSION)[:4])) + (0, 0, 0, 0)
VERSION_TUPLE = _nums[:4]


def version_info(exe_name, description):
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=VERSION_TUPLE, prodvers=VERSION_TUPLE, mask=0x3F, flags=0x0,
                          OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
        kids=[StringFileInfo([StringTable('040904B0', [
                  StringStruct('ProductName', 'Tweakset'),
                  StringStruct('FileDescription', description),
                  StringStruct('FileVersion', VERSION),
                  StringStruct('ProductVersion', VERSION),
                  StringStruct('InternalName', exe_name),
                  StringStruct('OriginalFilename', exe_name + '.exe'),
                  StringStruct('LegalCopyright', 'MIT License'),
              ])]),
              VarFileInfo([VarStruct('Translation', [0x0409, 1200])])])


datas = [('assets', 'assets'), ('LICENSE', '.'), ('THIRD_PARTY_NOTICES.md', '.')]
binaries = []
hiddenimports = []
datas += collect_data_files('customtkinter')
# Modules are discovered with pkgutil at runtime; import analysis can't see them.
hiddenimports += collect_submodules('gamemode.modules')
# NVML binding (Phase 5); gpu.py imports it lazily, so name it explicitly.
hiddenimports += ['pynvml']
tmp_ret = collect_all('pystray')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]

gui = Analysis(['game_mode_app.py'], binaries=binaries, datas=datas, hiddenimports=hiddenimports,
               noarchive=False, optimize=0)
NO_GUI = ['customtkinter', 'tkinter', 'pystray', 'PIL']
# --status with no app running names the journaled changes through the registry too.
cli = Analysis(['gamemode_cli.py'], hiddenimports=collect_submodules('gamemode.modules') + ['pynvml'],
               excludes=NO_GUI, noarchive=False, optimize=0)
# The restore tool loads modules through the registry (pkgutil), like the GUI.
rst = Analysis(['gamemode_restore.py'], hiddenimports=collect_submodules('gamemode.modules') + ['pynvml'],
               excludes=NO_GUI, noarchive=False, optimize=0)

gui_exe = EXE(PYZ(gui.pure), gui.scripts, [], exclude_binaries=True, name='Tweakset',
              console=False, uac_admin=False, upx=False, icon=['assets/icon.ico'],
              version=version_info('Tweakset', 'Tweakset'))
cli_exe = EXE(PYZ(cli.pure), cli.scripts, [], exclude_binaries=True, name='tweakset-cli',
              console=True, uac_admin=False, upx=False, icon=['assets/icon.ico'],
              version=version_info('tweakset-cli', 'Tweakset command line'))

rst_exe = EXE(PYZ(rst.pure), rst.scripts, [], exclude_binaries=True, name='TweaksetRestore',
              console=True, uac_admin=True, upx=False, icon=['assets/icon.ico'],
              version=version_info('TweaksetRestore', 'Tweakset restore tool'))

coll = COLLECT(gui_exe, gui.binaries, gui.datas, cli_exe, cli.binaries, cli.datas,
               rst_exe, rst.binaries, rst.datas, upx=False, upx_exclude=[], name='Tweakset')
