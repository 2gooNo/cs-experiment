@echo off
rem Starts the Zasya server (website + API) on http://localhost:8000.
rem Uses server\.venv (made by server\setup.ps1) when it exists, so the photo
rem checks work; otherwise the system Python, with the photo checks switched off.
rem Arguments are passed on, e.g.:  start-server.cmd --seed-demo --port 8080
rem Moderator accounts (these run and exit, also while the server is running):
rem   start-server.cmd --create-moderator          asks for username, email and password
rem   start-server.cmd --make-moderator NAME       or --remove-moderator NAME, or --list-moderators
rem To update, stop the running server first (Ctrl+C in its window): a second one won't start on the same port.
setlocal
set "ROOT=%~dp0"
if exist "%ROOT%server\.venv\Scripts\python.exe" (
  "%ROOT%server\.venv\Scripts\python.exe" "%ROOT%server\server.py" %*
) else (
  echo server\.venv not found: starting with the system Python. Run server\setup.ps1 to enable photo checks.
  python "%ROOT%server\server.py" %*
)
exit /b %ERRORLEVEL%
