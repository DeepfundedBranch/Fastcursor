# The window that test_uia.py and test_desktop.py act on. Every action goes to stdout and into the label "log".
# With -CoverX and -CoverY it is only a small window that stays above all others, with its middle at that point.
param([int]$CoverX = -1, [int]$CoverY = -1, [int]$CoverWidth = 120)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$form = New-Object System.Windows.Forms.Form
$form.StartPosition = 'Manual'

function Write-Log($text) {
    if ($log) { $log.Text = $text }
    [Console]::Out.WriteLine($text)
    [Console]::Out.Flush()
}

# The Name of a control becomes its AutomationId.
function Add-Control($type, $name, $text, $x, $y, $width, $height) {
    $control = New-Object "System.Windows.Forms.$type"
    $control.Name = $name
    $control.Text = $text
    $control.SetBounds($x, $y, $width, $height)
    $form.Controls.Add($control)
    return $control
}

if ($CoverX -ge 0) {
    $form.Text = 'Cover'
    $form.FormBorderStyle = 'None'
    $form.TopMost = $true
    $form.SetBounds($CoverX - $CoverWidth / 2, $CoverY - 40, $CoverWidth, 80)
    $form.Add_Shown({ Write-Log 'ready' })
    [System.Windows.Forms.Application]::Run($form)
    exit
}

$form.Text = 'fastcursor test app'
$form.SetBounds(120, 60, 640, 480)
$log = Add-Control Label log '' 10 400 400 24

$save = Add-Control Button save 'Save' 10 40 100 28
$save.Add_Click({ Write-Log 'save' })
$disabled = Add-Control Button disabled 'Not now' 120 40 100 28
$disabled.Enabled = $false

$ask = Add-Control Button ask 'Delete all...' 230 40 100 28
$ask.Add_Click({
    $answer = [System.Windows.Forms.MessageBox]::Show($form, 'Delete everything?', 'Question', 'YesNoCancel')
    Write-Log "answer $answer"
})

# A dialog without the standard dialog class, as many older programs have.
$own = Add-Control Button own 'Clean up' 10 320 100 28
$own.Add_Click({
    $modal = New-Object System.Windows.Forms.Form
    $modal.Text = 'Clean up'
    $modal.SetBounds(200, 150, 300, 160)
    $modal.StartPosition = 'Manual'
    $label = New-Object System.Windows.Forms.Label
    $label.Text = 'Erase the old files?'
    $label.SetBounds(10, 10, 250, 24)
    $ok = New-Object System.Windows.Forms.Button
    $ok.Text = 'OK'
    $ok.SetBounds(10, 60, 100, 28)
    $ok.DialogResult = 'OK'
    $note = New-Object System.Windows.Forms.TextBox
    $note.AccessibleName = 'Note'
    $note.SetBounds(120, 60, 100, 28)
    $modal.Controls.AddRange(@($label, $ok, $note))
    $modal.AcceptButton = $ok
    $modal.KeyPreview = $true
    $modal.Add_KeyDown({ if ($_.KeyCode -eq 'Escape') { $modal.Close() } })
    Write-Log "own dialog $($modal.ShowDialog($form))"
})

$vanish = Add-Control Button vanish 'Vanish' 340 40 100 28
$vanish.Add_Click({
    $vanish.Dispose()
    Write-Log 'vanish'
})

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 300
$timer.Add_Tick({
    $timer.Stop()
    $late = Add-Control Button late 'Late' 450 80 100 28
    $late.Add_Click({ Write-Log 'late' })
})
$later = Add-Control Button later 'Later' 450 40 100 28
$later.Add_Click({ $timer.Start() })

[void](Add-Control Label name_label 'Name' 10 84 60 20)
$name = Add-Control TextBox name '' 80 80 200 24
$name.AccessibleName = 'Name'
[void](Add-Control Label pin_label 'PIN' 10 114 60 20)
$pin = Add-Control TextBox pin '' 80 110 200 24
$pin.AccessibleName = 'PIN'
$pin.UseSystemPasswordChar = $true
$pin.Text = 'hunter2'
$pin.Add_TextChanged({ Write-Log 'PIN changed' })
$notes = Add-Control TextBox notes '' 10 150 270 90
$notes.AccessibleName = 'Notes'
$notes.Multiline = $true
$notes.SetBounds(10, 150, 270, 90)

$check = Add-Control CheckBox check 'Remember me' 10 250 150 24
$check.Add_CheckedChanged({ Write-Log "check $($check.Checked)" })

$color = Add-Control ComboBox color '' 10 285 150 24
$color.AccessibleName = 'Color'
$color.DropDownStyle = 'DropDownList'
foreach ($item in 'Red', 'Green', 'Blue') { [void]$color.Items.Add($item) }
$color.Add_SelectedIndexChanged({ Write-Log "color $($color.SelectedItem)" })

$rows = Add-Control ListBox rows '' 300 120 250 160
$rows.AccessibleName = 'People'
foreach ($i in 0..99) { [void]$rows.Items.Add("Row $i") }
$rows.Add_SelectedIndexChanged({ Write-Log "row $($rows.SelectedItem)" })

# A menu that Windows draws. It opens only for a real right click, and says which row was under the pointer.
$context = New-Object System.Windows.Forms.ContextMenu
foreach ($text in 'Profile', 'Mute') {
    $item = $context.MenuItems.Add($text)
    $item.Add_Click({ Write-Log "menu $($this.Text)" })
}
$context.Add_Popup({
    $place = $rows.PointToClient([System.Windows.Forms.Cursor]::Position)
    Write-Log "menu on $($rows.Items[$rows.IndexFromPoint($place)])"
})
$rows.ContextMenu = $context

# A menu that .NET draws, in a window of its own without a known class.
$bar = New-Object System.Windows.Forms.MenuStrip
$file = $bar.Items.Add('File')
$new = $file.DropDownItems.Add('New thing')
$new.Add_Click({ Write-Log 'new thing' })
$old = $file.DropDownItems.Add('Old thing')
$old.Enabled = $false
$form.Controls.Add($bar)
$form.MainMenuStrip = $bar

$pad = Add-Control Label pad 'Pad' 300 300 250 60
$pad.BorderStyle = 'FixedSingle'
$pad.Add_MouseClick({ Write-Log "click $($_.Button)" })
$pad.Add_MouseDoubleClick({ Write-Log "double $($_.Button)" })

$volume = Add-Control TrackBar volume '' 10 354 270 40
$volume.AccessibleName = 'Volume'
$volume.Maximum = 200
$volume.TickStyle = 'None'
$volume.Add_ValueChanged({ Write-Log "volume $($volume.Value)" })

# Drag and drop between two controls, the way Windows programs do it.
$parcel = Add-Control Button parcel 'Parcel' 120 320 75 28
$parcel.Add_MouseMove({
    if ($_.Button -eq 'Left') { Write-Log "drag ended $($parcel.DoDragDrop('parcel', 'Move'))" }
})
$shelf = Add-Control Button shelf 'Shelf' 205 320 75 28
$shelf.AllowDrop = $true
$shelf.Add_DragEnter({ $_.Effect = 'Move' })
$shelf.Add_DragDrop({ Write-Log "dropped $($_.Data.GetData('Text'))" })

$form.Add_Shown({ Write-Log 'ready' })
[System.Windows.Forms.Application]::Run($form)
