#Requires -Version 7.2
# Run only from the project entry points. No changes to the parent shell or global policies.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Split-Path -Parent $PSScriptRoot)).Path
$branch = 'feature/videoeditor-autoedit'
$session = 'VideoEditor'
$runDir = Join-Path $root '.orchestrate'
$workerNames = 've-codex-backend','ve-codex-frontend','ve-claude-backend','ve-claude-frontend'
$originalRoles = @('ve-lead','ve-codex-reviewer','ve-claude-reviewer') + $workerNames
$roles = $originalRoles
$secondReviewer = 've-codex-second-reviewer'
$secondMap = Join-Path $runDir 'second-reviewer.local'
if (Test-Path -LiteralPath $secondMap -PathType Leaf) { $roles += $secondReviewer }
$orchHome = Join-Path $HOME '.local/share/herdr-orchestra'

function Invoke-StudioProgram([string]$File, [string[]]$Arguments) {
    $output = & $File @Arguments 2>&1
    if ($LASTEXITCODE -ne 0) {
        $action = $Arguments[0]
        if ($File -eq 'herdr.exe') { $action = ($Arguments | Select-Object -Skip 2 -First 2) -join ' ' }
        $reason = ($output | Select-String 'agent_blocked|agent_prompt_stalled|agent_start_timeout|NO LEAD|already running|permission denied|not found|time[d ]?out' |
            ForEach-Object { $_.Matches[0].Value } | Select-Object -First 1)
        throw "$File $action failed (exit $LASTEXITCODE) $reason. Inspect the VideoEditor pane and the local Orchestra log before retrying."
    }
    $stdout = @($output | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] })
    if ($stdout.Count -lt @($output).Count) { Write-Warning "$File emitted diagnostics on stderr. Private details were omitted." }
    return ($stdout -join [Environment]::NewLine)
}

function Read-StudioHerdr([string[]]$Command) {
    $result = Invoke-StudioProgram 'herdr.exe' (@('--session', $session) + $Command)
    return ($result | ConvertFrom-Json -Depth 64).result
}

function Get-StudioAgents {
    foreach ($agent in (Read-StudioHerdr @('agent','list')).agents) {
        # A detected client can lose its optional label while the conversation is still live.
        if ($agent.PSObject.Properties['name']) { $agent }
        else { $agent | Select-Object *, @{Name='name'; Expression={''}} }
    }
}

function Read-StudioOrchestra {
    return (Invoke-StudioProgram 'orch.cmd' @('status','--json') | ConvertFrom-Json -Depth 64)
}

function Get-StudioDirectory([string]$Role) {
    if ($Role -in $workerNames) { return (Join-Path "$root-wt" $Role) }
    return $root
}

function Get-StudioKind([string]$Role) {
    if ($Role.StartsWith('ve-claude-')) { return 'claude' }
    return 'codex'
}

function Get-StudioModel([string]$Role) {
    if ((Get-StudioKind $Role) -eq 'claude') { return 'claude-opus-5-6' }
    return 'gpt-6.3-astra@max'
}

function Test-StudioSession {
    $inventory = Invoke-StudioProgram 'herdr.exe' @('session','list','--json') | ConvertFrom-Json
    $found = @($inventory.sessions | Where-Object name -ceq $session)
    if ($found.Count -gt 1) { throw 'Ambiguous VideoEditor session.' }
    return $found.Count -eq 1 -and $found[0].running
}

function Assert-StudioRuntime {
    $installed = Join-Path $HOME '.local/bin/orch.cmd'
    if ((Get-Command orch.cmd -CommandType Application).Source -ne $installed -or
        (Invoke-StudioProgram 'orch.cmd' @('--version')) -ne 'herdr-orchestra 6.63.9' -or
        (Invoke-StudioProgram 'herdr.exe' @('--version')) -ne 'herdr 0.9.5') {
        throw 'Unexpected Herdr or Orchestra runtime. Recheck command syntax and the selected installation.'
    }
    Get-Command pwsh.exe -CommandType Application -ErrorAction Stop | Out-Null
}

function Assert-StudioRouting {
    $named = Read-StudioHerdr @('pane','list')
    $default = (Invoke-StudioProgram 'herdr.exe' @('pane','list') | ConvertFrom-Json).result
    $explicitIds = @($named.panes.terminal_id | Sort-Object)
    $inheritedIds = @($default.panes.terminal_id | Sort-Object)
    if (-not $explicitIds.Count -or ($explicitIds -join ',') -cne ($inheritedIds -join ',')) {
        throw 'Herdr and Orchestra see different terminals. Inspect the VideoEditor session binding.'
    }
}

function Assert-StudioManager {
    $runtime = Join-Path $orchHome 'runtime/usr/bin/python3.exe'
    Invoke-StudioProgram $runtime @('-I','-S','-B','./scripts/check_manager.py') | Out-Null
}

function Stop-StudioManager {
    Assert-StudioManager
    Invoke-StudioProgram 'orch.cmd' @('stop') | Write-Host
    for ($i=0; $i -lt 15; $i++) {
        if (-not (Read-StudioOrchestra).manager.running) { return }
        Start-Sleep -Seconds 1
    }
    throw 'The previous manager still owns the lease. Wait for its active check to finish before resuming.'
}

function Get-StudioConversations {
    $savedPath = Join-Path $runDir 'team-sessions.local'
    if (Test-Path -LiteralPath $savedPath) {
        $saved = @(Get-Content -LiteralPath $savedPath -Raw | ConvertFrom-Json)
        if ($saved.Count -ne $originalRoles.Count -or (Compare-Object $originalRoles $saved.Name) -or
            @($saved.Conversation | Sort-Object -Unique).Count -ne $originalRoles.Count) {
            throw 'The local conversation map is incomplete. Recover it before taking over any existing pane.'
        }
        if ($secondReviewer -in $roles) {
            $extra = @(Get-Content -LiteralPath $secondMap -Raw | ConvertFrom-Json)
            if ($extra.Count -ne 1 -or $extra[0].Name -cne $secondReviewer -or
                $extra[0].Conversation -in $saved.Conversation -or
                $extra[0].Conversation -notmatch '^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$') {
                throw 'Restore the independent second reviewer map. Its conversation must be unique.'
            }
            $saved += $extra
        }
        return $saved
    } elseif ($secondReviewer -in $roles) {
        throw 'Restore the original seven conversation IDs before resuming independent review.'
    }
}

function Assert-StudioIdentity([object]$Evidence, [object[]]$Saved) {
    $prior = @($Saved | Where-Object Name -eq $Evidence.Name)
    if ($prior.Count -and $Evidence.Conversation -cne $prior[0].Conversation) {
        throw "$($Evidence.Name) has a different conversation. Preserve both IDs and inspect before adopting a replacement."
    }
}

function Assert-StudioAssignments([object[]]$Agents, [object[]]$Saved) {
    foreach ($record in $Saved) {
        $active = @($Agents | Where-Object {
            $_.PSObject.Properties['agent_session'] -and $_.agent_session.value -eq $record.Conversation
        })
        if ($active.Count -gt 1) { throw "Multiple clients are using the saved $($record.Name) conversation." }
        if ($active.Count -eq 1) {
            $owner = $active[0]
            $unnamed = !$owner.name -or ($record.Name -eq 've-lead' -and $owner.name -eq 'lead')
            if ((-not $unnamed -and $owner.name -ne $record.Name) -or
                $owner.cwd -ne (Get-StudioDirectory $record.Name) -or $owner.agent -ne (Get-StudioKind $record.Name)) {
                throw "The saved $($record.Name) conversation is active under another role or directory. No replacement started."
            }
        }
    }
}

function Wait-StudioForeground([string]$Pane) {
    # Herdr omits the foreground process until the new shell has initialized.
    for ($n=0; $n -lt 15; $n++) {
        $info = (Read-StudioHerdr @('pane','process-info','--pane',$Pane)).process_info
        if ($info.PSObject.Properties['foreground_processes'] -and $info.foreground_processes) { return $info }
        Start-Sleep -Milliseconds 250
    }
    throw "No foreground process detected in $Pane. No input sent."
}

function Assert-StudioShell([string]$Pane) {
    $info = Wait-StudioForeground $Pane
    $foreground = @($info.foreground_processes)
    if ($foreground.Count -ne 1 -or $foreground[0].pid -ne $info.shell_pid -or
        $foreground[0].name -notin 'pwsh.exe','powershell.exe','cmd.exe') {
        throw "$Pane has a foreground process. Wait for Herdr detection or inspect the tab. No input sent."
    }
}

function Test-StudioPlainResume([string]$Command, [string]$Conversation, [string]$Role) {
    # A quoted startup prompt may contain the word "resume".
    $tokens = @([regex]::Matches($Command, '(?:[^\s"]+|"(?:\\"|[^"])*")+') | ForEach-Object { $_.Value.Trim('"') })
    if (-not ($tokens -match '^(?:resume|--resume|--session-id)(?:=|$)')) { return $false }
    $ids = @($tokens | ForEach-Object { ($_ -replace '^--(?:resume|session-id)=','').Trim('"') } |
        Where-Object { $_ -match '^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$' })
    if ($ids.Count -ne 1 -or $ids[0] -ne $Conversation) {
        throw "The resume command for $Role does not confirm its Herdr conversation. Inspect the client before resuming."
    }
    # Herdr restores a saved tab with just the client, resume verb and conversation ID.
    $kind = Get-StudioKind $Role
    $verb = if ($kind -eq 'codex') { 'resume' } else { '--resume' }
    return $tokens.Count -eq 3 -and [IO.Path]::GetFileNameWithoutExtension($tokens[0]) -eq $kind -and
        $tokens[1] -ceq $verb -and $tokens[2] -ceq $Conversation
}

function Get-StudioAgentEvidence([object]$Agent, [string]$Role) {
    $kind = Get-StudioKind $Role
    $dir = Get-StudioDirectory $Role
    if ($Agent.agent -ne $kind -or $Agent.cwd -ne $dir) {
        throw "$Role has an unexpected client or directory. Inspect its terminal, no process was replaced."
    }
    $proc = Wait-StudioForeground $Agent.pane_id
    $cli = @($proc.foreground_processes | Where-Object { $_.name -in $kind,"$kind.exe" })
    if ($cli.Count -ne 1) { throw "Cannot identify one live $kind client in $Role." }
    $line = $cli[0].cmdline
    if (!$Agent.PSObject.Properties['agent_session'] -or $Agent.agent_session.kind -ne 'id' -or
        $Agent.agent_session.value -notmatch '^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$') {
        throw "$Role has no verified conversation yet. Check the folder prompt or sign-in in its named tab."
    }
    $restored = Test-StudioPlainResume $line $Agent.agent_session.value $Role
    $model = ((Get-StudioModel $Role) -split '@')[0]
    $effort = 'max'
    if ($kind -eq 'claude') {
        $modelOK = $line -match '--model\s+"?claude-opus-5-6"?(?:\s|$)' -and $line -match '--effort\s+"?max"?(?:\s|$)'
        if ($restored -and $secondReviewer -in $roles -and $Agent.agent_status -eq 'blocked') {
            $saved = @(Get-StudioConversations | Where-Object Name -eq $Role)
            $screen = Invoke-StudioProgram 'herdr.exe' @('--session',$session,'agent','read',$Agent.pane_id,'--source','visible','--lines','12')
            if ($saved.Count -eq 1 -and $saved[0].Conversation -ceq $Agent.agent_session.value -and
                $screen -match "You've hit your weekly limit") {
                # The saved plan benches both workers and assigns both reviews to Codex.
                $model = 'quota-blocked'
                $effort = 'unknown'
            }
        }
    } else {
        $modelOK = $line -match '(--model|-m)\s+"?gpt-6\.3-astra"?(?:\s|$)' -and $line -match 'model_reasoning_effort=max'
        if (-not $modelOK -and ($restored -or $Role -eq 've-lead')) {
            $screen = Invoke-StudioProgram 'herdr.exe' @('--session',$session,'agent','read',$Agent.pane_id,'--source','visible','--lines','12')
            $modelOK = $screen -match '(?im)^\s*GPT-6\.3 Astra max\s+·\s+'
        }
    }
    if (-not $modelOK -and $model -ne 'quota-blocked') { throw "Cannot verify $(Get-StudioModel $Role) at maximum effort in $Role. Check the client model selector." }
    [pscustomobject]@{
        Name=$Role; Pane=$Agent.pane_id; Tab=$Agent.tab_id; Client=$kind
        Model=$model; Effort=$effort; State=$Agent.agent_status
        Conversation=$Agent.agent_session.value; Process=$cli[0].pid
    }
}

function Get-StudioNameRepairs([object[]]$Agents, [object[]]$Saved) {
    Assert-StudioAssignments $Agents $Saved
    $workspace = Get-StudioWorkspace $Agents
    $named = @($Agents | Select-Object -ExpandProperty name)
    $missing = @($roles | Where-Object { $_ -notin $named })
    $occupied = @()
    if ($missing.Count) {
        $occupied = @((Read-StudioHerdr @('tab','list','--workspace',$workspace)).tabs |
            Where-Object label -in $missing | Select-Object -ExpandProperty tab_id)
    }
    foreach ($client in $Agents) {
        if ($client.workspace_id -ne $workspace) {
            if ($Saved.Count -and $client.PSObject.Properties['agent_session'] -and
                $client.agent_session.value -in $Saved.Conversation) {
                throw 'A saved VideoEditor conversation is active in another workspace. Inspect its tab before resuming.'
            }
            continue
        }
        if ($client.name -notin $roles -and $client.tab_id -notin $occupied -and !@($missing | Where-Object {
            $client.cwd -eq (Get-StudioDirectory $_) -and $client.agent -eq (Get-StudioKind $_)
        }).Count) { continue }
        if ($client.name -in $roles) {
            if (@($Agents | Where-Object name -eq $client.name).Count -ne 1) {
                throw "Duplicate VideoEditor client $($client.name). Inspect both tabs before resuming."
            }
            Assert-StudioIdentity (Get-StudioAgentEvidence $client $client.name) $Saved
            continue
        }
        if ($client.name -and $client.name -ne 'lead') {
            throw "Unexpected client label on $($client.pane_id). Check its identity before resuming."
        }
        $records = @($Saved | Where-Object {
            $client.PSObject.Properties['agent_session'] -and $_.Conversation -ceq $client.agent_session.value
        })
        if ($records.Count -ne 1 -or $records[0].Name -in $Agents.name) {
            throw "Cannot associate $($client.pane_id) with one saved VideoEditor role. Check docs/ORCHESTRA_RUNBOOK.md before resuming. No manager stopped."
        }
        Get-StudioAgentEvidence $client $records[0].Name
    }
}

function Get-StudioTeam {
    $agents = @(Get-StudioAgents)
    $saved = @(Get-StudioConversations)
    Assert-StudioAssignments $agents $saved
    Get-StudioWorkspace $agents | Out-Null
    $team = @(foreach ($role in $roles) {
        $match = @($agents | Where-Object name -eq $role)
        if ($match.Count -ne 1) { throw "Expected one $role in VideoEditor. Found $($match.Count)." }
        $item = Get-StudioAgentEvidence $match[0] $role
        Assert-StudioIdentity $item $saved
        $item
    })
    foreach ($field in 'Pane','Tab','Conversation','Process') {
        if (@($team | Select-Object -ExpandProperty $field -Unique).Count -ne $roles.Count) {
            throw "The VideoEditor roles do not have distinct $field values."
        }
    }
    return $team
}

function Save-StudioConversations([object[]]$Team) {
    $path = Join-Path $runDir 'team-sessions.local'
    $snapshot = @($Team | Where-Object Name -in $originalRoles | Select-Object Name,Conversation) | ConvertTo-Json
    if ((Test-Path -LiteralPath $path) -and (Get-Content -LiteralPath $path -Raw).Trim() -eq $snapshot) { return }
    Set-Content -LiteralPath "$path.tmp" -Value $snapshot -Encoding utf8NoBOM
    [IO.File]::Move("$path.tmp",$path,$true)
}

function Get-StudioWorkspace([object[]]$Agents) {
    $owned = @($Agents | Where-Object name -in $roles | Select-Object -ExpandProperty workspace_id -Unique)
    if ($owned.Count -gt 1) { throw 'The VideoEditor roles are split across workspaces. Check for duplicate clients.' }
    if ($owned.Count -eq 1) { return $owned[0] }
    $panes = @((Read-StudioHerdr @('pane','list')).panes | Where-Object { $_.pane_id -eq 'w1:p1' -and $_.cwd -eq $root })
    if ($panes.Count -ne 1) { throw 'VideoEditor has no identifiable project workspace. Open the project directory in its first tab.' }
    return $panes[0].workspace_id
}

function Initialize-StudioCheckout([string]$Role) {
    $dir = Get-StudioDirectory $Role
    if (-not (Test-Path -LiteralPath $dir)) {
        Invoke-StudioProgram 'git.exe' @('worktree','add','--detach',$dir,$branch) | Out-Null
    }
    $common = Invoke-StudioProgram 'git.exe' @('-C',$dir,'rev-parse','--path-format=absolute','--git-common-dir')
    $top = Invoke-StudioProgram 'git.exe' @('-C',$dir,'rev-parse','--show-toplevel')
    if ([IO.Path]::GetFullPath($common) -ne (Join-Path $root '.git') -or [IO.Path]::GetFullPath($top) -ne $dir) {
        throw "Unexpected checkout for $Role. Existing files were left alone."
    }
}

function Start-StudioClient([string]$Role, [string]$Pane, [string]$Conversation) {
    $kind = Get-StudioKind $Role
    $argsForClient = @('--model',((Get-StudioModel $Role) -split '@')[0])
    $message = "You are $Role. Read AGENTS.md before acting. Wait for the VideoEditor Orchestra assignment. No files, external operations or other agents. Reply VE_READY $Role."
    if ($Role -eq 've-lead') {
        $message = 'You are ve-lead. Use the project Orchestra runbook, native orch-run events and both independent reviewers. Startup and initial dispatch are managed by the project launcher. Do not push, finish, start a second manager, or change any other session. Reply VE_READY ve-lead.'
    }
    if ($Role -like '*-reviewer') {
        $message = "You are $Role. Independent read-only reviewer. Follow docs/ORCHESTRA_RUNBOOK.md for dual review on actual patches, no source edits or publishing. Wait for a review assignment. Reply VE_READY $Role."
    }
    if ($kind -eq 'codex') {
        $argsForClient += @('-c','model_reasoning_effort=max','--approve-for-me')
        if ($Conversation) { $argsForClient = @('resume') + $argsForClient + @($Conversation) }
    } else {
        $argsForClient += @('--effort','max','--permission-mode','acceptEdits')
        if ($Role -eq 've-claude-reviewer') { $argsForClient = @('--disallowedTools','Edit,Write,NotebookEdit') + $argsForClient }
        if ($Conversation) { $argsForClient += @('--resume',$Conversation) }
    }
    if (-not $Conversation) { $argsForClient += @($message) }
    Write-Host "Starting $Role in $Pane"
    $command = @('agent','start',$Role,'--kind',$kind,'--pane',$Pane,'--timeout','90000','--') + $argsForClient
    Read-StudioHerdr $command | Out-Null
    for ($tryNumber=1; $tryNumber -le 30; $tryNumber++) {
        $live = @(Get-StudioAgents | Where-Object pane_id -eq $Pane)
        if ($live.Count -eq 1 -and $live[0].name -eq $Role -and $live[0].PSObject.Properties['agent_session']) { return }
        Start-Sleep -Seconds 1
    }
    throw "$Role started without a conversation. Inspect the client prompt in $Pane before resuming."
}

function Connect-StudioRole([string]$Role, [string]$Workspace, [object[]]$Saved) {
    $dir = Get-StudioDirectory $Role
    $kind = Get-StudioKind $Role
    $agents = @(Get-StudioAgents)
    Assert-StudioAssignments $agents $Saved
    $present = @($agents | Where-Object name -eq $Role)
    if ($present.Count -gt 1) { throw "Duplicate name $Role. No replacement started." }
    if ($present.Count -eq 1) {
        Assert-StudioIdentity (Get-StudioAgentEvidence $present[0] $Role) $Saved
        return
    }
    $previous = @($Saved | Where-Object Name -eq $Role)
    $conversation = ''
    if ($previous.Count -eq 1) {
        $conversation = $previous[0].Conversation
        if ($conversation -notmatch '^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$') { throw "Invalid saved ID for $Role." }
    }
    $tabs = @((Read-StudioHerdr @('tab','list','--workspace',$Workspace)).tabs | Where-Object label -eq $Role)
    if ($tabs.Count -gt 1) { throw "Ambiguous $Role tabs. No client started." }
    $panes = @((Read-StudioHerdr @('pane','list')).panes | Where-Object workspace_id -eq $Workspace)
    $candidates = @($agents | Where-Object {
        $_.workspace_id -eq $Workspace -and $_.agent -eq $kind -and $_.cwd -eq $dir -and
        (!$_.name -or ($Role -eq 've-lead' -and $_.name -eq 'lead')) -and
        ($Role -in $workerNames -or ($tabs.Count -eq 1 -and $_.tab_id -eq $tabs[0].tab_id) -or
         ($Role -eq 've-lead' -and $_.pane_id -eq 'w1:p1') -or
         ($conversation -and $_.PSObject.Properties['agent_session'] -and $_.agent_session.value -eq $conversation))
    })
    if ($candidates.Count -gt 1) { throw "Multiple detected clients could belong to $Role. No rename attempted." }
    if ($candidates.Count -eq 1) {
        $verified = Get-StudioAgentEvidence $candidates[0] $Role
        Assert-StudioIdentity $verified $Saved
        Read-StudioHerdr @('agent','rename',$verified.Pane,$Role) | Out-Null
        if ($tabs.Count -eq 0) { Read-StudioHerdr @('tab','rename',$verified.Tab,$Role) | Out-Null }
        return
    }
    $unassigned = @($agents | Where-Object {
        $_.workspace_id -eq $Workspace -and $_.cwd -eq $dir -and $_.agent -eq $kind -and $_.name -notin $roles
    })
    if ($unassigned.Count) { throw "An unclaimed $kind client exists in the directory for $Role. Check its identity first." }
    foreach ($unknown in @($panes | Where-Object { $_.cwd -eq $dir -and -not $_.PSObject.Properties['agent'] })) {
        $info = Wait-StudioForeground $unknown.pane_id
        if (@($info.foreground_processes | Where-Object name -in $kind,"$kind.exe").Count) {
            throw "A $kind process is awaiting Herdr detection. Inspect $($unknown.pane_id) before resuming."
        }
    }
    if ($tabs.Count -eq 1) {
        $shell = @($panes | Where-Object tab_id -eq $tabs[0].tab_id)
        if ($shell.Count -ne 1 -or $shell[0].cwd -ne $dir -or $shell[0].PSObject.Properties['agent']) {
            throw "The existing $Role tab is occupied or has changed directory. No input sent."
        }
        $pane = $shell[0].pane_id
    } elseif ($Role -eq 've-lead' -and $panes.Count -eq 1 -and $panes[0].cwd -eq $dir -and -not $panes[0].PSObject.Properties['agent']) {
        $pane = $panes[0].pane_id
        Read-StudioHerdr @('tab','rename',$panes[0].tab_id,$Role) | Out-Null
    } else {
        $tab = Read-StudioHerdr @('tab','create','--workspace',$Workspace,'--cwd',$dir,'--label',$Role,'--no-focus')
        $pane = $tab.root_pane.pane_id
    }
    Assert-StudioShell $pane
    $latest = @(Get-StudioAgents)
    Assert-StudioAssignments $latest $Saved
    if (@($latest | Where-Object {
        $_.name -eq $Role -or $_.pane_id -eq $pane -or
        ($conversation -and $_.PSObject.Properties['agent_session'] -and $_.agent_session.value -eq $conversation)
    }).Count) { throw "$Role or its saved conversation is already active. No duplicate was started." }
    Start-StudioClient $Role $pane $conversation
}

function Test-StudioPlanNotes([string]$Plan, [string]$Reference) {
    # Orchestra's add_plan_note inserts one bullet immediately below this heading.
    $lines = $Plan.Trim().Split("`n")
    $position = 0
    $afterHeading = $false
    foreach ($expected in $Reference.Trim().Split("`n")) {
        if ($afterHeading) {
            while ($position -lt $lines.Count -and $lines[$position] -cne $expected -and
                   $lines[$position] -cmatch '^- \S[^\r\n]*$') {
                $position++
            }
        }
        if ($position -ge $lines.Count -or $lines[$position] -cne $expected) { return $false }
        $afterHeading = $expected -ceq 'Notes from user:'
        $position++
    }
    return $position -eq $lines.Count
}

function Get-StudioReassignedPlan([string]$Reference) {
    # The owner kept all three Claude conversations and authorized an independent Codex reviewer.
    $plan = $Reference.Replace('The independent second reviewer ve-claude-reviewer',
        'Keep all Claude panes untouched during the weekly limit. The independent second reviewer ve-codex-second-reviewer')
    $plan = $plan.Replace("Prefer: ve-claude-backend`nModel: claude-opus-5-6","Prefer: ve-codex-backend`nModel: gpt-6.3-astra@max")
    $plan = $plan.Replace("Prefer: ve-claude-frontend`nModel: claude-opus-5-6","Prefer: ve-codex-frontend`nModel: gpt-6.3-astra@max")
    return $plan.Replace("Plain: Music analysis, local availability and recommendations`nPrefer: ve-codex-frontend",
        "Plain: Music analysis, local availability and recommendations`nPrefer: ve-codex-backend")
}

function Assert-StudioPlan {
    $file = Join-Path $runDir 'plan.md'
    $template = Join-Path $PSScriptRoot 'VideoEditorPlan.md'
    $statePath = Join-Path $runDir 'state.json'
    if (-not (Test-Path -LiteralPath $file)) {
        if ((Test-Path -LiteralPath $statePath) -or $secondReviewer -in $roles) { throw 'Restore the missing plan.md from backup before resuming saved state.' }
        Copy-Item -LiteralPath $template -Destination $file
    }
    $plan = (Get-Content -LiteralPath $file -Raw).Replace("`r`n","`n")
    $reference = (Get-Content -LiteralPath $template -Raw).Replace("`r`n","`n")
    $saved = Test-Path -LiteralPath $statePath -PathType Leaf
    if ($secondReviewer -in $roles) {
        if (!$saved) { throw 'Restore the original Orchestra state before resuming the temporary assignments.' }
        $reference = Get-StudioReassignedPlan $reference
    }
    if ($plan.Trim() -cne $reference.Trim() -and (-not $saved -or -not (Test-StudioPlanNotes $plan $reference))) {
        throw 'The live plan differs outside the saved milestone notes. Preserve both plans and reconcile them before starting.'
    }
    if (-not $saved) {
        Invoke-StudioProgram 'orch.cmd' @('sync') | Write-Host
    }
    $state = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json -Depth 80
    if ($state.branch -ne $branch -or $state.base -ne 'main' -or $state.orch_mode -ne 'panes' -or
        $state.isolation -ne 'worktree' -or $state.workers.PSObject.Properties.Name.Count -ne 4 -or
        $state.reviewer -ne 've-codex-reviewer' -or $state.lead.name -ne 've-lead' -or
        $state.lead.model -ne (Get-StudioModel 've-lead') -or $state.reviewer_info.model -ne (Get-StudioModel $state.reviewer) -or
        $state.lead_mode -ne 'events' -or !$state.auto_dispatch -or ($state.order -join ',') -cne 'M1,M2,M3,M4,M5,M6,M7' -or
        $state.branch_check -ne 'always' -or $state.parallel_checks -ne 1 -or $state.max_parallel -ne 4 -or
        $state.check -ne 'pwsh.exe -NoProfile -NonInteractive -File ./scripts/Test-VideoEditor.ps1' -or
        $state.setup -ne 'pwsh.exe -NoProfile -NonInteractive -File ./scripts/Initialize-VideoEditorWorktree.ps1') {
        throw 'The saved plan does not match the approved VideoEditor configuration. Inspect orch status and the project plan.'
    }
    $sections = $reference -csplit '(?m)^## \[x\] M[1-7]: '
    foreach ($id in $state.order) {
        $task = $state.tasks.$id
        $section = $sections[[int]$id.Substring(1)].Split("`n")
        $dependencies = [regex]::Matches($section[1], '\bM[1-7]\b') | ForEach-Object Value
        if ($task.review -isnot [bool] -or !$task.review -or
            $section -cnotcontains "Prefer: $($task.prefer)" -or $section -cnotcontains "Model: $($task.model)" -or
            ($task.deps -join ',') -cne ($dependencies -join ',')) {
            throw "Saved $id routing, dependencies or independent review settings differ from the project plan."
        }
    }
    foreach ($role in $workerNames) {
        $worker = $state.workers.$role
        if ($secondReviewer -in $roles) {
            $benched = $worker.PSObject.Properties['off'] -and $worker.off
            if ($benched -ne ($role -like 've-claude-*') -or ($benched -and $worker.task)) {
                throw "Duty mismatch for $role. Check the approved assignments before resuming."
            }
        }
        if ($worker.kind -ne (Get-StudioKind $role) -or $worker.model -ne (Get-StudioModel $role)) {
            throw "Invalid worker setting for $role. No model was substituted."
        }
        if ($worker.dir) {
            $native = $worker.dir -replace '^/([a-zA-Z])/','$1:/'
            if ([IO.Path]::GetFullPath($native) -ne (Get-StudioDirectory $role)) { throw "Unexpected worktree for $role." }
        }
    }
}

function Show-StudioStatus {
    $failure = $null
    if (Test-StudioSession) {
        Assert-StudioRouting
        try {
            Get-StudioTeam | Format-Table Name,Pane,Tab,Client,Model,Effort,State -AutoSize | Out-Host
        } catch {
            $failure = $_
            $directories = @($roles | ForEach-Object { Get-StudioDirectory $_ })
            Get-StudioAgents | Where-Object { $_.name -in $roles -or ((!$_.name -or $_.name -eq 'lead') -and $_.cwd -in $directories) } |
                Format-Table name,pane_id,tab_id,agent,agent_status -AutoSize | Out-Host
        }
    } else { Write-Host 'The VideoEditor session is offline.' }
    if (Test-Path -LiteralPath (Join-Path $runDir 'state.json')) {
        $report = Read-StudioOrchestra
        if ($secondReviewer -in $roles) { Write-Host "Temporary assignments: Codex engineers, independent reviewer $secondReviewer. Claude panes retained." }
        if ($report.manager.running) { Assert-StudioManager }
        Write-Host "Autopilot running = $($report.manager.running)   $($report.branch)   Open lead events = $($report.lead.open)"
        $report.milestones | Format-Table id,status,worker,attempt,review_round,title -AutoSize | Out-Host
    } else { Write-Host 'No saved Orchestra state.' }
    if ($failure) { throw $failure }
}

function Start-StudioRun {
    Assert-StudioPlan
    $initial = Read-StudioOrchestra
    $saved = @(Get-StudioConversations)
    if ($initial.manager.running) {
        Assert-StudioManager
        $present = @()
        if (Test-StudioSession) {
            Assert-StudioRouting
            $live = @(Get-StudioAgents)
            $repairs = @(Get-StudioNameRepairs $live $saved)
            foreach ($item in $repairs) {
                Read-StudioHerdr @('agent','rename',$item.Pane,$item.Name) | Out-Null
            }
            if ($repairs.Count) {
                $live = @(Get-StudioAgents)
                if (@(Get-StudioNameRepairs $live $saved).Count) {
                    throw 'Herdr did not confirm the recovered names. Inspect the VideoEditor tabs before resuming.'
                }
            }
            $present = @($live | Where-Object name -in $roles)
        }
        if ($present.Count -ne $roles.Count -or (Compare-Object $roles $present.name)) {
            Write-Warning 'The live team is incomplete. Pausing only its verified manager before repairing missing roles.'
            Stop-StudioManager
        }
    }
    if (-not (Test-StudioSession)) {
        Start-Process -FilePath 'herdr.exe' -ArgumentList @('--session',$session) -WorkingDirectory $root -WindowStyle Normal
        for ($i=0; $i -lt 20 -and -not (Test-StudioSession); $i++) { Start-Sleep -Seconds 1 }
        if (-not (Test-StudioSession)) { throw 'The VideoEditor session did not become ready within 20 seconds.' }
    }
    foreach ($model in 'gpt-6.3-astra@max','claude-opus-5-6') {
        Invoke-StudioProgram 'orch.cmd' @('models','check',$model) | Out-Null
    }
    Assert-StudioRouting
    $current = Read-StudioOrchestra
    if (-not $current.manager.running) {
        $workspace = Get-StudioWorkspace @(Get-StudioAgents)
        foreach ($role in $roles) {
            if ($role -in $workerNames) { Initialize-StudioCheckout $role }
            Connect-StudioRole $role $workspace $saved
        }
    }
    $team = @(Get-StudioTeam)
    Save-StudioConversations $team
    $onDuty = @($team | Where-Object { $secondReviewer -notin $roles -or $_.Client -ne 'claude' })
    if (@($onDuty | Where-Object State -in 'blocked','unknown').Count) {
        Write-Warning 'One or more clients need attention. Inspect the named tab. The manager can still supervise other roles.'
    }
    if (-not $current.manager.running -and -not $current.all_done -and $current.counts.landed -eq 0 -and
        $current.milestones[0].attempt -eq 0 -and $current.milestones[0].status -eq 'pending') {
        Invoke-StudioProgram 'orch.cmd' @('start') | Write-Host
    }
    $check = Invoke-StudioProgram 'orch.cmd' @('team','up','--dry-run')
    if ($check -notmatch 'every agent in the plan is running') { throw 'Native Orchestra readiness check failed. Inspect the VideoEditor tabs.' }
    $status = Read-StudioOrchestra
    if ($status.all_done) {
        Write-Host 'Orchestra has no unfinished tasks. See docs/VALIDATION_REPORT.md for acceptance evidence.'
        return
    }
    if ($status.manager.running) { return }
    $state = Get-Content -LiteralPath (Join-Path $runDir 'state.json') -Raw | ConvertFrom-Json -Depth 80
    if ($state.tasks.M1.status -eq 'pending' -and $state.tasks.M1.attempt -eq 0 -and
        -not $state.tasks.M1.PSObject.Properties['go'] -and $status.counts.landed -eq 0) {
        Invoke-StudioProgram 'orch.cmd' @('dispatch','M1','--to','ve-codex-backend') | Write-Host
    } else {
        Invoke-StudioProgram 'orch.cmd' @('resume') | Write-Host
    }
    for ($i=0; $i -lt 8; $i++) {
        $now = Read-StudioOrchestra
        if ($now.manager.running) { Assert-StudioManager; return }
        if ($now.all_done) { return }
        Start-Sleep -Seconds 1
    }
    throw 'No active event manager after startup. Inspect .orchestrate/manager.out and autopilot.log before retrying.'
}

function Invoke-VideoEditorTeam([ValidateSet('Start','Status','Stop')][string]$Operation) {
    $context = @{
        HERDR_SESSION=$session; HERDR_SOCKET_PATH=$null; HERDR_ENV=$null; HERDR_PANE_ID=$null
        ORCH_MODE='panes'; ORCH_SENTINEL_REPORTS='off'; ORCH_AUTO_UPDATE='off'
        # The local MSYS bridge rewrites the slash command as a Windows path.
        ORCH_NO_UPDATE_CHECK='1'; ORCH_LEAD_COMPACT='0'; ORCH_COMPACT='0'; GIT_TERMINAL_PROMPT='0'
        # The largest planned task is 150 minutes, followed by real camera and browser checks.
        ORCH_CODER_BUDGET_MIN='180'; ORCH_REVIEW_BUDGET_MIN='60'
    }
    $prior = @{}
    $lock = $null
    Push-Location -LiteralPath $root
    try {
        if ($env:ORCH_DRIVER) { throw 'Use a normal PowerShell terminal outside the event manager.' }
        foreach ($key in $context.Keys) {
            $prior[$key] = [Environment]::GetEnvironmentVariable($key)
            Set-Item -LiteralPath "Env:$key" -Value $context[$key]
        }
        Assert-StudioRuntime
        $top = Invoke-StudioProgram 'git.exe' @('rev-parse','--show-toplevel')
        if ([IO.Path]::GetFullPath($top) -ne $root -or (Split-Path -Leaf $root) -ne 'VideoEditor' -or
            -not (Test-Path -LiteralPath (Join-Path $root '.git') -PathType Container)) {
            throw 'Run the team from the main VideoEditor checkout, never from a worker or another project.'
        }
        if ($Operation -eq 'Status') { Show-StudioStatus; return }
        if ((Invoke-StudioProgram 'git.exe' @('branch','--show-current')) -ne $branch) {
            throw "Switch to $branch in the main checkout before changing the team."
        }
        if (-not (Test-Path -LiteralPath $runDir)) {
            if ($Operation -eq 'Stop') { Write-Host 'No VideoEditor run to stop.'; return }
            New-Item -ItemType Directory -Path $runDir | Out-Null
        }
        if ((Get-Item -LiteralPath $runDir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'Use a local .orchestrate directory within VideoEditor.'
        }
        $lock = [IO.File]::Open((Join-Path $runDir 'team.lock'),'OpenOrCreate','ReadWrite','None')
        $log = Join-Path $runDir 'team.log'
        Add-Content -LiteralPath $log -Value "$([datetime]::UtcNow.ToString('o')) $Operation requested"
        if ($Operation -eq 'Stop') {
            if (Test-Path -LiteralPath (Join-Path $runDir 'state.json')) {
                $status = Read-StudioOrchestra
                if ($status.branch -ne $branch) { throw 'Refusing to stop another run.' }
                if ($status.manager.running) { Stop-StudioManager }
            }
            Write-Host 'VideoEditor event manager stopped. Conversations, worktrees and services retained.'
        } else {
            Start-StudioRun
            Show-StudioStatus
        }
        Add-Content -LiteralPath $log -Value "$([datetime]::UtcNow.ToString('o')) $Operation completed"
    } catch {
        if ($null -ne $lock) {
            Add-Content -LiteralPath $log -Value "$([datetime]::UtcNow.ToString('o')) $Operation failed $($_.Exception.GetType().Name) line $($_.InvocationInfo.ScriptLineNumber)"
        }
        throw
    } finally {
        if ($null -ne $lock) { $lock.Dispose() }
        foreach ($key in $prior.Keys) { Set-Item -LiteralPath "Env:$key" -Value $prior[$key] }
        Pop-Location
    }
}
