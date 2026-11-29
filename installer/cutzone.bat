@echo off
setlocal
set APPDIR=%~dp0
set PATH=%APPDIR%runtime\bin;%PATH%
set GST_PLUGIN_PATH=%APPDIR%runtime\lib\gstreamer-1.0
set GST_PLUGIN_SCANNER=%APPDIR%runtime\libexec\gstreamer-1.0\gst-plugin-scanner.exe
set GST_REGISTRY=%APPDIR%gst-registry.bin
set PYTHONHOME=%APPDIR%runtime
cd /d "%APPDIR%app"
start "CutZone" "%APPDIR%runtime\bin\python.exe" klip.py %*
endlocal
