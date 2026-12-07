# PyInstaller build of the Station Monitor. Run tools/build_exe.py, which
# sets STATION_MONITOR_SOURCE to the folder holding station_monitor.py.
#
# One folder, two programs sharing _internal (Python and the libraries):
#   StationMonitor.exe         no window; the startup task and a double-click run it
#   StationMonitorConsole.exe  a console; the batch files run it, and an update's installer
# The folder is not packed into one exe: an exe that unpacks itself at each
# start is slower, and antivirus programs flag that kind more often.

import os

from PyInstaller.utils.hooks import collect_submodules

source = os.environ["STATION_MONITOR_SOURCE"]

# The monitor imports its libraries inside functions; PyInstaller finds those
# imports, but bleak chooses its Windows backend at run time, and the WinRT
# packages it uses are namespace packages. `selftest` checks the result.
hidden = ["updater"]
if os.name == "nt":
    hidden += collect_submodules("bleak.backends.winrt") + collect_submodules("winrt")

a = Analysis(
    [os.path.join(source, "station_monitor.py")],
    pathex=[source],
    hiddenimports=hidden,
    excludes=["tkinter"],
)
pyz = PYZ(a.pure)

common = dict(exclude_binaries=True, debug=False, strip=False, upx=False)
gui = EXE(pyz, a.scripts, [], name="StationMonitor", console=False, **common)
console = EXE(pyz, a.scripts, [], name="StationMonitorConsole", console=True, **common)
COLLECT(gui, console, a.binaries, a.datas, strip=False, upx=False, name="StationMonitor")
