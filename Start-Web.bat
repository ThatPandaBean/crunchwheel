@echo off
rem Opens the browser version at http://localhost:8790 (only this PC can reach it).
rem Close this window to stop it.
start "" http://localhost:8790
python -m http.server 8790 --bind 127.0.0.1 --directory "%~dp0web"
