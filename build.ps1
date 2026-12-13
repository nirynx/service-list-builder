$ErrorActionPreference = "Stop"

function main() {
    if (Test-Path ".\build\") {
        Remove-Item -Path ".\build\" -Recurse -Force
    }

    New-Item -ItemType Directory -Path ".\build\service-list-builder\" -Force | Out-Null
    New-Item -ItemType Directory -Path ".\build\pyinstaller\" -Force | Out-Null

    $entryPoint = (Resolve-Path ".\service_list_builder\main.py").Path
    $pkgPath = (Resolve-Path ".\service_list_builder").Path

    Push-Location ".\build\pyinstaller\"
    try {
        python -m PyInstaller $entryPoint `
            --onefile `
            --windowed `
            --uac-admin `
            --paths $pkgPath `
            --name service-list-builder
    } finally {
        Pop-Location
    }

    Copy-Item ".\build\pyinstaller\dist\service-list-builder.exe" ".\build\service-list-builder\"
    Copy-Item ".\service_list_builder\lists.ini" ".\build\service-list-builder\"
    Copy-Item ".\service_list_builder\NSudo\NSudoLG.exe" ".\build\service-list-builder\"
    Copy-Item ".\Launch-ServiceListBuilder.bat" ".\build\service-list-builder\"

    Write-Host "Build completed: .\build\service-list-builder\"
    return 0
}

$_exitCode = main
exit $_exitCode
