#Requires -Version 5.1
# Compiles uia_bridge.cs with the C# compiler that ships with Windows. No Visual Studio needed.
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSEdition -eq 'Core') {
    # TypeLibConverter only exists in Windows PowerShell 5.1.
    & "$env:WINDIR\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File $MyInvocation.MyCommand.Path
    exit $LASTEXITCODE
}
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$bin = Join-Path $root 'bin'
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$core = Join-Path $env:WINDIR 'System32\UIAutomationCore.dll'
foreach ($f in $csc, $core) { if (-not (Test-Path $f)) { throw "Missing $f" } }
New-Item -ItemType Directory -Force $bin | Out-Null
$interop = Join-Path $bin 'Interop.UIAutomationClient.dll'
$exe = Join-Path $bin 'uia-bridge.exe'

if (-not (Test-Path $interop)) {
    Add-Type -TypeDefinition @'
using System; using System.IO; using System.Reflection; using System.Runtime.InteropServices; using System.Runtime.InteropServices.ComTypes;
public class UiaInteropGen : ITypeLibImporterNotifySink {
  [DllImport("oleaut32.dll", CharSet = CharSet.Unicode)] static extern int LoadTypeLib(string f, out ITypeLib t);
  public static void Run(string tlb, string dll) {
    ITypeLib t; Marshal.ThrowExceptionForHR(LoadTypeLib(tlb, out t));
    new TypeLibConverter().ConvertTypeLibToAssembly(t, dll, TypeLibImporterFlags.None, new UiaInteropGen(), null, null, "UIAutomationClient", null).Save(Path.GetFileName(dll));
  }
  public void ReportEvent(ImporterEventKind k, int c, string m) {}
  public Assembly ResolveRef(object t) { return null; }
}
'@
    Push-Location $bin
    try { [UiaInteropGen]::Run($core, $interop) } finally { Pop-Location }
}
& $csc /nologo /optimize+ /platform:x64 /target:exe "/out:$exe" "/r:$interop" /r:System.Web.Extensions.dll (Join-Path $root 'uia_bridge.cs')
if ($LASTEXITCODE -ne 0) { throw "csc failed: $LASTEXITCODE" }
Write-Host "Built $exe"
