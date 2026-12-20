@echo off
rem gsa = Gemini SubAgent: hand a question or task to the Gemini desktop app and print its reply.
rem   gsa "question"            gsa --new "question"         gsa --task Desktop "task"
rem   gsa --help                for all options (python -m gcu.ask)
setlocal
set "GSA_HOME=%~dp0.."
set "PYTHONUTF8=1"
set "PYTHONPATH=%GSA_HOME%"
"%GSA_HOME%\.venv\Scripts\python.exe" -m gcu.ask %*
exit /b %ERRORLEVEL%
