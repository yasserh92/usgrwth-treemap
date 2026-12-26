@echo off
cd /d "C:\Users\LEGION\.gemini\antigravity\brain\265490ba-4a11-4c90-8177-821191f8a76a\scratch\USGRWTH_Modern"
title USGRWTH Treemap
echo Updating weights from Lunate...
python update.py > update_log.txt 2>&1
echo Starting server...
start /b python -m http.server 8000
timeout /t 2 /nobreak >nul
start http://localhost:8000
