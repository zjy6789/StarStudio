# Only attach to an existing interactive Photoshop. No arbitrary action/script input.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('inspect','copy','transfer')][string]$Mode,
    [int]$Document = 0, [string]$DocumentName,
    [int]$Source = 0, [string]$SourceName,
    [string]$AnchorKey, [string]$AnchorName, [int]$AnchorID = 0,
    [string]$GroupKey, [string]$GroupName, [int]$GroupID = 0
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
try {
    if ($PSVersionTable.PSEdition -ne 'Desktop') { throw 'Use Windows PowerShell 5.1 powershell.exe.' }
    if ($Mode -ne 'inspect' -and ($Document -le 0 -or !$DocumentName)) { throw 'Specify target ID and exact name.' }
    if ($Mode -eq 'transfer' -and ($Source -le 0 -or !$SourceName -or !$AnchorName -or !$GroupName -or
        $AnchorID -le 0 -or $GroupID -le 0 -or !$AnchorKey -or !$GroupKey)) { throw 'Specify both documents and both layer keys, names and IDs.' }
    $params = [ordered]@{mode=$Mode.ToLowerInvariant();document=$Document;documentName=$DocumentName
        source=$Source;sourceName=$SourceName;anchorName=$AnchorName;anchorID=$AnchorID;anchorKey=$AnchorKey
        groupName=$GroupName;groupID=$GroupID;groupKey=$GroupKey}
    $payload = (ConvertTo-Json -InputObject $params -Compress).Replace([string][char]0x2028,'\u2028').Replace([string][char]0x2029,'\u2029')
    $template = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'photoshop.jsx') -Raw -Encoding UTF8
    $script = $template.Replace('/* STARSTUDIO_REQUEST */null',$payload)
    $photoshop = [Runtime.InteropServices.Marshal]::GetActiveObject('Photoshop.Application')
    $reply = $photoshop.DoJavaScript($script)
    $data = ConvertFrom-Json -InputObject $reply
    if ($null -eq $data.ok) { throw 'No verified response. Inspect before retrying.' }
    Write-Output $reply
    if (!$data.ok) { exit 3 }
} catch {
    Write-Output (ConvertTo-Json -Compress -InputObject @{ok=$false;error=$_.Exception.Message})
    exit 4
}
