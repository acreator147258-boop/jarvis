param([string[]]$pages)
Add-Type -AssemblyName System.Drawing
$d='C:\Users\user\Desktop\Irene\panel\shots'
$e='C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
foreach($pg in $pages){
  $png="$d\$pg.png"
  Start-Process -FilePath $e -ArgumentList '--headless=new','--disable-gpu','--hide-scrollbars',"--user-data-dir=$d\prof",'--window-size=1420,900','--virtual-time-budget=14000',"--screenshot=$png","http://127.0.0.1:8741/#$pg" -Wait -WindowStyle Hidden
  $i=[System.Drawing.Image]::FromFile($png); $c=[System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | ? MimeType -eq 'image/jpeg'
  $p=New-Object System.Drawing.Imaging.EncoderParameters(1); $p.Param[0]=New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality,[long]88)
  $i.Save("$d\$pg.jpg",$c,$p); $i.Dispose()
}

