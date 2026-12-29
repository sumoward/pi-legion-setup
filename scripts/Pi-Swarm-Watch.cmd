@echo off
rem Double-click for the live view in a plain terminal. Read only; close the window to stop.
title Pi Swarm
wsl.exe -d Ubuntu -e bash -lc "~/pi-swarm.sh watch"
if errorlevel 1 pause
