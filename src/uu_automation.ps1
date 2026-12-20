$ErrorActionPreference = "Stop"
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,WindowsBase
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Collections.Generic;
public static class UUWindow {
    delegate bool Visitor(IntPtr h, IntPtr param);
    [DllImport("user32.dll")] static extern bool EnumWindows(Visitor visitor, IntPtr param);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out int processId);
    [DllImport("user32.dll")] static extern bool GetClientRect(IntPtr h, [Out] int[] rect);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsWindowEnabled(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr h, int mode);
    [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr h, uint cmd);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] public static extern bool SetProp(IntPtr h,string key,IntPtr value);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] public static extern IntPtr GetProp(IntPtr h,string key);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] public static extern IntPtr RemoveProp(IntPtr h,string key);
    [DllImport("user32.dll",SetLastError=true)] public static extern bool PostMessage(IntPtr h, int message, IntPtr wp, IntPtr lp);
    [DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr ctx);
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h,IntPtr after,int x,int y,int w,int height,uint flags);
    [DllImport("user32.dll",SetLastError=true)] public static extern IntPtr SendMessageTimeout(IntPtr h,int msg,IntPtr wp,IntPtr lp,int flags,int ms,out IntPtr result);
    [DllImport("user32.dll")] public static extern bool GetCursorPos([Out] int[] pt);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, [Out] int[] rect);
    public static int Pid(IntPtr h) { int id; GetWindowThreadProcessId(h,out id); return id; }
    public static IntPtr[] All(int process) {
        var results = new List<IntPtr>();
        EnumWindows((h,p)=>{ if(Pid(h)==process) results.Add(h); return true; },IntPtr.Zero);
        return results.ToArray();
    }
    public static int[] Size(IntPtr h) {
        int[] rect = new int[4]; GetClientRect(h,rect); return rect;
    }
}
"@
$A=[System.Windows.Automation.AutomationElement]
function nodes($root) {
    $root.FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition)
}
function invokeControl($control) {
    $control.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
}
function tops {
    foreach ($h in [UUWindow]::All($owner)) {
        if (![UUWindow]::IsWindowVisible($h) -and $h -ne $mainH) {continue}
        try {
            $e=$A::FromHandle($h)
            if ($e.Current.NativeWindowHandle -eq $h.ToInt64()) {$e}
        } catch {}
    }
}

function findHome {
    foreach ($p in Get-Process -Name GameViewer -ErrorAction SilentlyContinue) {
        if ($p.SessionId -ne $session) {continue}
        foreach ($h in [UUWindow]::All($p.Id)) {
            if ([UUWindow]::Size($h)[2] -lt 130) {continue}
            try {
                $el=$A::FromHandle($h)
                if ($el.Current.NativeWindowHandle -eq $h.ToInt64() -and $el.Current.AutomationId -eq 'HomePageMainWindow') {return $el}
            } catch {}
        }
    }
}

function startClient {
    foreach ($key in 'HKLM:\SOFTWARE','HKLM:\SOFTWARE\WOW6432Node','HKCU:\SOFTWARE') {
        $app=Get-ItemProperty -LiteralPath "$key\Microsoft\Windows\CurrentVersion\Uninstall\GameViewer" -Name DisplayIcon -ErrorAction SilentlyContinue
        if (!$app) {continue}
        $path=($app.DisplayIcon -replace ',\d+$','').Trim('"')
        if ((Split-Path $path -Leaf) -eq 'GameViewer.exe' -and (Test-Path -LiteralPath $path -PathType Leaf)) {
            Start-Process -FilePath $path -WindowStyle Hidden
            return
        }
    }
    throw "请先启动并登录 UU"
}

# Qt checks the pointer against the custom tile even on a window message.
# Only the hidden UU window moves. No global mouse, keyboard or clipboard events.
function localPress($root,$item) {
    $h=[intptr]$root.Current.NativeWindowHandle
    if ([UUWindow]::Pid($h) -ne $owner -or ![UUWindow]::IsWindowEnabled($h) -or !$item.Current.IsEnabled) {throw "窗口不可用"}
    if ([UUWindow]::IsWindowVisible($h) -or [UUWindow]::IsIconic($h)) {throw "请稍后重试"}
    $r=$root.Current.BoundingRectangle
    $b=$item.Current.BoundingRectangle
    if ($b.IsEmpty -or $b.Width -lt 4 -or !$r.Contains($b)) {throw "控件位置无效"}
    $old=[UUWindow]::SetThreadDpiAwarenessContext([intptr](-4))
    $pos=New-Object 'int[]' 4
    $cur=New-Object 'int[]' 2
    $moved=$false
    try {
        $size=[UUWindow]::Size($h);$w=$size[2];$height=$size[3]
        if ($w -lt 200 -or $height -lt 120 -or [Math]::Abs($w/$r.Width-$height/$r.Height) -gt .02) {throw "窗口布局已变更"}
        $x=[int](($b.Left-$r.Left+$b.Width/2)*$w/$r.Width)
        $y=[int](($b.Top-$r.Top+$b.Height/2)*$height/$r.Height)
        $point=[intptr](($y -shl 16) -bor $x)
        if (![UUWindow]::GetWindowRect($h,$pos) -or ![UUWindow]::GetCursorPos($cur)) {throw "窗口不可用"}
        # Wait for a short idle interval instead of competing with a moving pointer.
        $next=New-Object 'int[]' 2
        for ($i=0;$i -lt 32;$i++) {
            Start-Sleep -Milliseconds 130
            if (![UUWindow]::GetCursorPos($next)) {throw "桌面不可用"}
            if ($cur[0] -eq $next[0] -and $cur[1] -eq $next[1]) {break}
            [array]::Copy($next,$cur,2)
        }
        if ($i -eq 32 -or [UUWindow]::IsWindowVisible($h)) {throw "窗口正在使用"}
        $moved=[UUWindow]::SetWindowPos($h,[intptr]1,($cur[0]-$x),($cur[1]-$y),0,0,17)
        if (!$moved) {throw "窗口不可用"}
        $out=[intptr]0
        foreach ($m in 512,513,514) {
            Start-Sleep -Milliseconds 16
            if ([UUWindow]::Pid($h) -ne $owner) {throw "窗口已关闭"}
            $wp=[intptr][int]($m -eq 513)
            if (![UUWindow]::SendMessageTimeout($h,$m,$wp,$point,2,500,[ref]$out).ToInt64()) {throw "控件无响应"}
        }
    } finally {
        if ($moved -and [UUWindow]::Pid($h) -eq $owner) {
            [void][UUWindow]::SetWindowPos($h,[intptr]1,$pos[0],$pos[1],0,0,17)
        }
        [void][UUWindow]::SetThreadDpiAwarenessContext($old)
    }
}

function getTiles($root) {
    $items=@(nodes $root)
    if ($items.Current.AutomationId -contains 'ControllerInfoView' -or $items.Current.AutomationId -contains 'ControlledMessageCard') {throw "UU 被控中"}
    $names=@($items | Where-Object {$_.Current.AutomationId -eq 'DevicesSubView.DeviceLeafItem.textLabel' -and $_.Current.Name -ceq $target})
    if ($names.Count -ne 1) {throw "请核对 UU 设备名称，确保没有重名"}
    $selected=@($items | Where-Object {$_.Current.AutomationId -eq 'DeviceInfoTitle.textLabel' -and $_.Current.Name -ceq $target})
    if ($selected.Count -ne 1) {
        $leaf=[System.Windows.Automation.TreeWalker]::RawViewWalker.GetParent($names[0])
        if ($leaf.Current.AutomationId -ne 'DevicesSubView.DeviceLeafItem') {throw "无法识别设备"}
        localPress $root $leaf
    }
    for ($i=0;$i -lt 15;$i++) {
        $items=@(nodes $root)
        $titles=@($items | Where-Object {$_.Current.AutomationId -eq 'DeviceInfoTitle.textLabel'})
        if ($titles.Count -eq 1 -and $titles[0].Current.Name -ceq $target) {
            $more=@($items | Where-Object {$_.Current.AutomationId -eq 'DesktopWidget.DesktopBottomWidget.DesktopButton' -and $_.Current.BoundingRectangle.Width -eq $_.Current.BoundingRectangle.Height})
            if ($more.Count -eq 1) {return $more[0]}
        }
        Start-Sleep -Milliseconds 120
    }
    throw "请检查 UU 对端在线状态及被控状态"
}

function openMenu($root) {
    $tile=getTiles $root
    $existing=@([UUWindow]::All($owner) | Where-Object {[UUWindow]::IsWindowVisible($_)})
    localPress $root $tile
    for ($i=0;$i -lt 30;$i++) {
        foreach ($h in [UUWindow]::All($owner)) {
            if ($existing -contains $h -or ![UUWindow]::IsWindowVisible($h) -or [UUWindow]::GetWindow($h,4) -ne $mainH) {continue}
            $menu=$A::FromHandle($h)
            $controls=@(nodes $menu)
            if ($controls.Current.AutomationId -notcontains 'MoreToolsWindow') {continue}
            $row=@($controls | Where-Object {$_.Current.AutomationId -eq 'contentWidget.portMappingRow'})
            if ($row.Count -eq 1 -and $row[0].Current.IsEnabled -and $controls.Current.Name -contains '端口映射') {
                [void][UUWindow]::ShowWindowAsync($h,0)
                invokeControl $row[0]
                return
            }
            $dismiss=@($controls | Where-Object {$_.Current.AutomationId -eq 'MoreToolsWindow.footerWidget.footerSecondarySlot.closeButton'})
            if ($dismiss.Count -eq 1) {invokeControl $dismiss[0]}
            throw "端口映射不可用"
        }
        Start-Sleep -Milliseconds 45
    }
    throw "无法打开 UU 更多工具"
}
function addEditor($panel) {
    $labels=@(nodes $panel | Where-Object {$_.Current.Name -eq '映射列表'})
    if ($labels.Count -ne 1) {throw '无法识别映射列表'}
    $walker=[System.Windows.Automation.TreeWalker]::RawViewWalker
    $add=$walker.GetNextSibling($labels[0])
    if (!$add) {
        # In the empty state UU paints its only Add action inside the table.
        $items=@(nodes $panel)
        $table=@($items | Where-Object {$_.Current.ControlType.ProgrammaticName -eq 'ControlType.Table'})
        $headers=@($items | Where-Object {$_.Current.ControlType.ProgrammaticName -eq 'ControlType.Header'})
        if ((ruleState $items) -ne 'empty' -or $table.Count -ne 1 -or ($headers.Current.Name -join '|') -ne '名称|本地端口|目标地址|目标端口|映射状态|操作') {throw "列表布局已变化"}
        $bounds=$table[0].Current.BoundingRectangle
        if ([Math]::Abs($bounds.Width/$bounds.Height-1.716) -gt .025) {throw "表格尺寸已变化"}
        $hit=[Windows.Rect]::new($bounds.Left+$bounds.Width*.48,$bounds.Top+$bounds.Height*.615,$bounds.Width*.04,$bounds.Height*.04)
        $add=@{Current=@{IsEnabled=$true;BoundingRectangle=$hit}}
    } else {
        $b=$add.Current.BoundingRectangle
        $r=$labels[0].Current.BoundingRectangle
        if (!$add -or $add.Current.ControlType.ProgrammaticName -ne 'ControlType.Group' -or $b.Left -le $r.Right -or $b.Top -ne $r.Top -or $b.Height -ne $r.Height -or $b.Width -gt 3*$b.Height) {throw '未找到添加按钮'}
    }
    $h=[intptr]$panel.Current.NativeWindowHandle
    if ([UUWindow]::IsIconic($h)) {[void][UUWindow]::ShowWindowAsync($h,4)}
    [void][UUWindow]::ShowWindowAsync($h,0)
    try {
        Start-Sleep -Milliseconds 160
        localPress $panel $add
        Start-Sleep -Milliseconds 260
    } finally {
        [void][UUWindow]::ShowWindowAsync($h,7)
    }
}
function fillRule($panel) {
    $items=@(nodes $panel)
    if ($items.Current.Name -notcontains '添加映射规则') {throw '未进入添加映射规则'}
    $fields=[ordered]@{name='TwinSync';localPort='22222';targetHost='127.0.0.1';targetPort='22'}
    $patterns=@{}
    foreach ($key in $fields.Keys) {
        $box=@($items | Where-Object {$_.Current.AutomationId -eq "PortMappingRuleEditorClass.$($key)Widget.$($key)Edit"})
        if ($box.Count -ne 1) {throw "请检查 UU 表单"}
        $edit=@(nodes $box[0] | Where-Object {$_.Current.ControlType.ProgrammaticName -eq 'ControlType.Edit'})
        if ($edit.Count -ne 1) {throw "请检查 UU 输入框"}
        $patterns[$key]=$edit[0].GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
        $patterns[$key].SetValue($fields[$key])
    }
    foreach ($key in $fields.Keys) {
        if ($patterns[$key].Current.Value -cne $fields[$key]) {throw "UU 规则校验失败"}
    }
    $save=@($items | Where-Object {$_.Current.AutomationId -eq 'PortMappingRuleEditorClass.saveBtn' -and $_.Current.Name -eq '保存后立即启用'})
    if ($save.Count -ne 1 -or !$save[0].Current.IsEnabled -or (ruleState @(nodes $panel)) -ne 'empty') {throw "映射列表已变化"}
    invokeControl $save[0]
}

function matchingPanel($panel) {
    if ($panel.Current.AutomationId -ne 'PortMappingMainWindow') {return $false}
    $labels=@(nodes $panel | Where-Object {$_.Current.ControlType.ProgrammaticName -eq 'ControlType.Text'})
    return ($labels.Current.Name -ccontains $target -and $labels.Current.Name -contains '端口映射')
}

function ruleState($items) {
    $cells=@($items | Where-Object {$_.Current.ControlType.ProgrammaticName -eq 'ControlType.DataItem'})
    if ($cells.Count -eq 0) {return 'empty'}
    if ($cells.Count -eq 6 -and ($cells[0..3].Current.Name -join '|') -ceq 'TwinSync|22222|127.0.0.1|22') {return 'exclusive'}
    return 'shared'
}

function release {
    foreach ($p in Get-Process -Name GameViewer -ErrorAction SilentlyContinue) {
        if ($p.SessionId -ne $session) {continue}
        foreach ($h in [UUWindow]::All($p.Id)) {
            if ([UUWindow]::GetProp($h,$tag).ToInt64() -ne 1) {continue}
            try {
                $panel=$A::FromHandle($h)
                if (!(matchingPanel $panel)) {return 'changed'}
                $items=@(nodes $panel)
                if ((ruleState $items) -ne 'exclusive' -or $items.Current.AutomationId -contains 'CommandMessageBox' -or $items.Current.AutomationId -contains 'PortMappingRuleEditorClass') {return 'shared'}
                if ([UUWindow]::GetProp($h,$tag).ToInt64() -ne 1) {return 'changed'}
                if (![UUWindow]::PostMessage($h,16,[intptr]0,[intptr]0)) {return 'failed'}
                for ($i=0;$i -lt 30;$i++) {
                    Start-Sleep -Milliseconds 80
                    if ([UUWindow]::GetProp($h,$tag).ToInt64() -ne 1) {return 'closed'}
                    $items=@(nodes $panel)
                    $title=@($items | Where-Object {$_.Current.AutomationId -eq 'CommandMessageBox.titleLabel' -and $_.Current.Name -eq '确定要关闭端口映射吗？'})
                    $ok=@($items | Where-Object {$_.Current.AutomationId -eq 'CommandMessageBox.okBtn' -and $_.Current.Name -eq '确定'})
                    if ($title.Count -eq 1 -and $ok.Count -eq 1 -and (ruleState $items) -eq 'exclusive' -and [UUWindow]::GetProp($h,$tag).ToInt64() -eq 1) {
                        invokeControl $ok[0]
                        return 'closed'
                    }
                }
                return 'unconfirmed'
            } finally {
                [void][UUWindow]::RemoveProp($h,$tag)
            }
        }
    }
    return 'gone'
}

function acquire {
    $root=findHome
    $visible=$false
    $mini=$false
    $tray=$false
    if ($root) {
        $mainH=[intptr]$root.Current.NativeWindowHandle
        $owner=$root.Current.ProcessId
        if (tops | Where-Object {$_.Current.AutomationId -eq 'PortMappingMainWindow'}) {return 'existing'}
        $visible=[UUWindow]::IsWindowVisible($mainH)
        $mini=[UUWindow]::IsIconic($mainH)
        if (!$visible -and @(nodes $root).Count -eq 0) {
            $tray=$true
            $root=$null
        }
    }
    if (!$root) {
        startClient
        for ($i=0;$i -lt 60;$i++) {
            Start-Sleep -Milliseconds 100
            $root=findHome
            if ($root -and @(nodes $root).Count -gt 0) {break}
        }
        if (!$root) {throw "请登录 UU"}
        $mainH=[intptr]$root.Current.NativeWindowHandle
        $owner=$root.Current.ProcessId
        $mini=$true
        $visible=!$tray
        if ($tray) {[void][UUWindow]::ShowWindowAsync($mainH,0)}
        else {[void][UUWindow]::ShowWindowAsync($mainH,7)}
        Start-Sleep -Milliseconds 120
    }
    $initial=@(nodes $root)
    if ($initial.Current.AutomationId -contains 'ControllerInfoView' -or $initial.Current.AutomationId -contains 'ControlledMessageCard') {return 'controlled'}
    if (![UUWindow]::IsWindowEnabled($mainH)) {throw "UU 正在处理其他操作"}
    $before=@([UUWindow]::All($owner))
    try {
        if ([UUWindow]::IsIconic($mainH)) {[void][UUWindow]::ShowWindowAsync($mainH,4)}
        [void][UUWindow]::ShowWindowAsync($mainH,0)
        Start-Sleep -Milliseconds 180
        openMenu $root
    } finally {
        if ($visible -and [UUWindow]::Pid($mainH) -eq $owner) {
            $restore=if ($mini) {7} else {4}
            [void][UUWindow]::ShowWindowAsync($mainH,$restore)
        }
    }
    $adding=$false
    for ($i=0;$i -lt 90;$i++) {
        Start-Sleep -Milliseconds 80
        foreach ($h in [UUWindow]::All($owner)) {
            if ($before -contains $h -or ![UUWindow]::IsWindowVisible($h)) {continue}
            $panel=$A::FromHandle($h)
            if ($panel.Current.NativeWindowHandle -ne $h.ToInt64() -or !(matchingPanel $panel)) {continue}
            $items=@(nodes $panel)
            $state=ruleState $items
            if ($state -eq 'empty') {
                if ($adding -or $i -lt 12 -or $items.Current.Name -notcontains '已连接') {continue}
                if ($items.Current.AutomationId -contains 'PortMappingRuleEditorClass') {return 'shared'}
                $adding=$true
                addEditor $panel
                fillRule $panel
                continue
            }
            if ($state -ne 'exclusive') {return 'shared'}
            if (![UUWindow]::SetProp($h,$tag,[intptr]1)) {return 'shared'}
            if ($env:TS_UU_MIN -eq '1') {[void][UUWindow]::ShowWindowAsync($h,7)}
            return 'opened'
        }
    }
    throw "无法识别 UU 映射窗口"
}

$session=(Get-Process -Id $PID).SessionId
$target=$env:TS_UU_PEER
$tag='TwinSync.UU.'+$env:TS_UU_TOKEN
if (!$target -or $env:TS_UU_TOKEN -notmatch '^[a-f0-9]{32}$') {throw "缺少设备名称或会话标识"}
if ($env:TS_UU_ACTION -eq 'open') {acquire}
elseif ($env:TS_UU_ACTION -eq 'close') {release}
