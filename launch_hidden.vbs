Set WshShell = CreateObject("WScript.Shell")
WshShell.Run "cmd /c cd /d ""C:\Users\LEGION\.gemini\antigravity\brain\265490ba-4a11-4c90-8177-821191f8a76a\scratch\USGRWTH_Modern"" && python -m http.server 8000", 0, False
WScript.Sleep 2000
WshShell.Run "http://localhost:8000", 1, False
