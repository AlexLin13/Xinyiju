@echo off
rem Opens the workbench. The escapes spell its Chinese command name, so this works under any code page.
cd /d "%~dp0"
python -c "import sys; sys.path.insert(0, 'src'); from xinyiju.book_app import main; raise SystemExit(main(['\u5de5\u4f5c\u53f0', *sys.argv[1:]]))" %*
if errorlevel 1 pause
