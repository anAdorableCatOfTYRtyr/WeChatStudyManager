param(
    [Parameter(Mandatory = $true)][string]$Package,
    [Parameter(Mandatory = $true)][string]$Fixture
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
if (Test-Path -LiteralPath $Fixture) { throw 'Use a new directory for the test profile.' }
$Fixture = [IO.Path]::GetFullPath($Fixture)
[void][IO.Directory]::CreateDirectory($Fixture)
$extracted = Join-Path $Fixture 'extracted'
Expand-Archive -LiteralPath $Package -DestinationPath $extracted
$bundle = Join-Path $extracted 'WeChatStudyManager'
$exe = Join-Path $bundle 'WeChatStudyManager.exe'
$cli = Join-Path $bundle 'WeChatStudyManager-CLI.exe'
$env:WSM_DATA_HOME = Join-Path $Fixture 'profile'
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
foreach ($name in @('PYTHONPATH','PYTHONHOME','QT_PLUGIN_PATH','QT_QPA_PLATFORM','QT_QPA_PLATFORM_PLUGIN_PATH')) {
    [Environment]::SetEnvironmentVariable($name, $null, 'Process')
}

Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;

public static class WsmReleaseWindows {
    private delegate bool Visitor(IntPtr window, IntPtr extra);
    [DllImport("user32.dll")] private static extern bool EnumWindows(Visitor visitor, IntPtr extra);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    private static extern int GetWindowText(IntPtr window, StringBuilder text, int size);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr window, uint message, IntPtr a, IntPtr b);

    public static IntPtr Find(uint owner, string title) {
        IntPtr found = IntPtr.Zero;
        EnumWindows((window, unused) => {
            uint pid;
            GetWindowThreadProcessId(window, out pid);
            if (pid != owner) return true;
            var text = new StringBuilder(512);
            GetWindowText(window, text, text.Capacity);
            if (title != text.ToString()) return true;
            found = window;
            return false;
        }, IntPtr.Zero);
        return found;
    }
}
'@

function Wait-Result([scriptblock]$Probe, [string]$Failure) {
    $deadline = [DateTime]::UtcNow.AddSeconds(18)
    do {
        $value = & $Probe
        if ($value) { return $value }
        Start-Sleep -Milliseconds 150
    } while ([DateTime]::UtcNow -lt $deadline)
    throw $Failure
}

function Wait-Window([string]$Title) {
    Wait-Result {
        if ($app.HasExited) { throw "The desktop exited with $($app.ExitCode)." }
        $window = [WsmReleaseWindows]::Find($app.Id, $Title)
        if ($window -ne [IntPtr]::Zero) { $window }
    } "Window did not appear: $Title"
}

function Wait-Control([IntPtr]$Window, [string]$Name) {
    $element = [System.Windows.Automation.AutomationElement]::FromHandle($Window)
    $condition = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::NameProperty, $Name
    )
    Wait-Result { $element.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $condition) } "Control missing: $Name"
}

function Click([IntPtr]$Window, [string]$Name) {
    (Wait-Control $Window $Name).GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
}

function Close-Window([IntPtr]$Window) {
    [void][WsmReleaseWindows]::PostMessage($Window, 16, [IntPtr]::Zero, [IntPtr]::Zero)
}

function Run-Cli {
    $result = & $cli --json @args
    if ($LASTEXITCODE -ne 0) { throw "CLI failed: $args" }
    $result | Out-String | ConvertFrom-Json
}

$app = $null
$repeat = $null
try {
    $app = Start-Process -FilePath $exe -WorkingDirectory $Fixture -WindowStyle Hidden -PassThru
    $root = Wait-Window '微信学习资料智能归档管理器'
    Click (Wait-Window '创建桌面快捷方式') '暂不创建'
    Click $root '目录设置…'
    $settings = Wait-Window '目录设置'
    [void](Wait-Control $settings '选择资料库目录')
    [void](Wait-Control $settings '新建资料库…')
    Close-Window $settings
    [void](Wait-Result { -not [WsmReleaseWindows]::IsWindowVisible($settings) } 'Settings did not close.')
    Write-Output 'PASS desktop first-run prompt and directory settings'

    $archive = Join-Path $Fixture '英语四级'
    $incoming = Join-Path $Fixture '微信 下载'
    [void][IO.Directory]::CreateDirectory($incoming)
    $created = Run-Cli paths create-archive $archive
    if ($created.keywords.course -ne '大学英语' -or $created.keywords.body.Count -ne 16) { throw 'Keyword pack missing.' }
    $file = Join-Path $archive '课程笔记.txt'
    Set-Content -LiteralPath $file -Value '本讲涵盖链式法则与导数。' -Encoding utf8
    [void](Run-Cli index)
    Click $root '搜索资料库…'
    $search = Wait-Window '搜索资料库'
    $query = Wait-Control $search '资料搜索关键词'
    $query.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue('链式')
    [void](Wait-Control $search '课程笔记.txt')
    Close-Window $search
    [void](Wait-Result { -not [WsmReleaseWindows]::IsWindowVisible($search) } 'Search did not close.')
    Write-Output 'PASS packaged CLI and desktop share a profile and Chinese full-text index'

    Close-Window $root
    [void](Wait-Result { -not [WsmReleaseWindows]::IsWindowVisible($root) } 'The main window did not close to the tray.')
    $repeat = Start-Process -FilePath $exe -WorkingDirectory $Fixture -WindowStyle Hidden -PassThru
    if (-not $repeat.WaitForExit(10000) -or $repeat.ExitCode -ne 0) { throw 'The duplicate process did not exit.' }
    [void](Wait-Result { [WsmReleaseWindows]::IsWindowVisible($root) } 'The original main window was not restored.')
    [void](Wait-Control $root '目录设置…')
    Write-Output 'PASS closing and reopening restores the original desktop window'

    [void](Run-Cli groups add '高等数学' --template)
    [void](Run-Cli paths set-wechat $incoming)
    $toggle = Wait-Control $root '自动添加微信下载'
    $toggle.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern).Toggle()
    [void](Wait-Control $root '自动添加已开启')
    $original = Join-Path $incoming '高数导数课件.txt'
    Set-Content -LiteralPath $original -Value '链式法则与复合函数求导。' -Encoding utf8
    $copy = Join-Path $archive '高等数学/01_课件/高数导数课件.txt'
    [void](Wait-Result { Test-Path -LiteralPath $copy } 'The watcher did not archive the new file.')
    if ((Get-FileHash -LiteralPath $original).Hash -ne (Get-FileHash -LiteralPath $copy).Hash) {
        throw 'The copies do not match.'
    }
    $records = Run-Cli history --origin wechat
    if ($records.target -notcontains $copy) { throw 'The archive history did not record the new file.' }
    Write-Output 'PASS packaged watchdog copies new files, verifies SHA-256 and records history'
} finally {
    foreach ($owned in @($repeat, $app)) {
        if ($owned -and -not $owned.HasExited) { Stop-Process -Id $owned.Id -ErrorAction SilentlyContinue }
    }
}
