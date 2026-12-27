@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0" || exit /b 1
call :build
set "result=%errorlevel%"
if not "%result%"=="0" echo 打包失败，请查看上方报错。
popd
if /i not "%~1"=="--no-pause" pause
exit /b %result%

:build
echo [1/5] 检查构建环境
node -e "const [major,minor]=process.versions.node.split('.').map(Number); process.exit(major>22 || major===22 && minor>=12 ? 0 : 1)" >nul 2>&1
if errorlevel 1 (
    echo 请安装 Node.js 22.12 或更高版本。
    exit /b 1
)
where pnpm >nul 2>&1 || (
    echo 请先安装 pnpm 11，安装命令为 npm install -g pnpm@11
    exit /b 1
)
set "venvPython=%CD%\.venv-web\Scripts\python.exe"
set "checkPython=import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) and sys.maxsize > 2**32 else 1)"
if not exist "%venvPython%" (
    py -3.12 -c "%checkPython%" >nul 2>&1
    if errorlevel 1 (
        python -c "%checkPython%" >nul 2>&1 || goto pythonError
        python -m venv .venv-web || exit /b 1
    ) else (
        py -3.12 -m venv .venv-web || exit /b 1
    )
)
"%venvPython%" -c "%checkPython%" || goto pythonError

echo [2/5] 安装 Python 依赖
"%venvPython%" -m pip install --disable-pip-version-check -r requirements.txt || exit /b 1

echo [3/5] 安装前端依赖并构建界面
set "storeOption="
if exist ".build-tools\store\" set "storeOption=--store-dir ../../.build-tools/store"
call pnpm --dir tlbb/web install --frozen-lockfile %storeOption% || exit /b 1
call pnpm --dir tlbb/web run build || exit /b 1

echo [4/5] 打包桌面程序
cd tlbb || exit /b 1
"%venvPython%" -m PyInstaller --clean --noconfirm pkg_web.spec || exit /b 1

echo [5/5] 压缩发布目录
"%venvPython%" -m zipfile -c dist\DouziAssistant.zip dist\DouziAssistant || exit /b 1
echo 打包完成，请解压整个压缩包后运行。
echo "%CD%\dist\DouziAssistant.zip"
exit /b 0

:pythonError
echo 请安装 64 位 Python 3.12，并检查 .venv-web 是否由该版本创建。
exit /b 1
