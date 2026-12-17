# MailStream helper - opens dispatch mails in classic Outlook, ready to send.
#
# Run by Windows for a mailstream: link (see launcher.vbs), which MailStream's
# Open in Outlook button hands to the browser:
#     mailstream:open?server=https://<the office server>:10000&ticket=<one-time>
# It fetches the mails the ticket names, opens each in a new Outlook message
# window - the formatted table as the body, every file attached - and tells
# MailStream it is open. Nothing is sent: that is the person pressing Send.
#
# Safety: links are taken only from this office's own server names (filled in
# when the helper was downloaded), only over https, and a ticket works once.
param([string]$Link)

$ErrorActionPreference = 'Stop'
$Allowed = @(__ALLOWED_HOSTS__)

function Show-Problem([string]$Message) {
    Add-Type -AssemblyName PresentationFramework
    [void][System.Windows.MessageBox]::Show($Message, 'MailStream', 'OK', 'Warning')
    exit 1
}

try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Add-Type -AssemblyName System.Web

    $query = $Link -replace '^mailstream:(//)?open/?\??', ''
    $params = [System.Web.HttpUtility]::ParseQueryString($query)
    $server = $params['server']
    $ticket = $params['ticket']
    if (-not $server -or -not $ticket) { Show-Problem 'This MailStream link is incomplete.' }
    if ($ticket -notmatch '^[A-Za-z0-9_-]{20,100}$') { Show-Problem 'This MailStream link is damaged.' }
    $uri = [Uri]$server
    if ($uri.Scheme -ne 'https' -or ($Allowed -notcontains $uri.Host.ToLower())) {
        Show-Problem "MailStream links are only taken from this office's server, not $($uri.Host)."
    }
    $base = $uri.GetLeftPart([UriPartial]::Authority)

    $data = Invoke-RestMethod -Uri "$base/helper/draft/$ticket" -UseBasicParsing
    if (-not $data.ok) { Show-Problem $data.error }

    try { $outlook = New-Object -ComObject Outlook.Application }
    catch { Show-Problem 'Classic Outlook is not installed on this PC. (The new Outlook cannot be opened by other programs.)' }

    $work = Join-Path $env:TEMP ('mailstream-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $work | Out-Null
    try {
        foreach ($draft in $data.drafts) {
            $mail = $outlook.CreateItem(0)
            $mail.To = $draft.to
            $mail.CC = $draft.cc
            $mail.BCC = $draft.bcc
            $mail.Subject = $draft.subject
            if ($draft.sender) {
                foreach ($account in $outlook.Session.Accounts) {
                    if ($account.SmtpAddress -and $account.SmtpAddress.ToLower() -eq $draft.sender.ToLower()) {
                        $mail.SendUsingAccount = $account
                    }
                }
            }
            $mail.HTMLBody = $draft.html
            $n = 0
            foreach ($file in $draft.files) {
                $n++
                $folder = Join-Path $work ("{0}-{1}" -f $draft.dispatch_id, $n)
                New-Item -ItemType Directory -Path $folder | Out-Null
                $name = ($file.name -replace '[\\/:*?"<>|]', '_')
                $path = Join-Path $folder $name
                Invoke-WebRequest -Uri ($base + $file.url) -OutFile $path -UseBasicParsing
                [void]$mail.Attachments.Add($path)
            }
            $mail.Display($false)
            Invoke-RestMethod -Method Post -Uri "$base/helper/draft/$ticket/opened" `
                -Body @{ dispatch_id = $draft.dispatch_id } -UseBasicParsing | Out-Null
        }
    }
    finally {
        # Outlook keeps its own copy of each attachment once added.
        Remove-Item -Recurse -Force -LiteralPath $work -ErrorAction SilentlyContinue
    }
}
catch {
    Show-Problem ('MailStream could not open the mail in Outlook: ' + $_.Exception.Message)
}
