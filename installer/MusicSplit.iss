; Build only from an inspected lightweight release staging directory.
#ifndef ReleaseStage
  #error Define ReleaseStage as an absolute path to the inspected release staging directory
#endif
[Setup]
AppId={{D118660C-BE15-4859-AF05-0E04BC9B535C}
AppName=MusicSplit
AppVersion=0.1.2
DefaultDirName={localappdata}\Programs\MusicSplit
DefaultGroupName=MusicSplit
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputBaseFilename=MusicSeparation_AI-Setup
UninstallDisplayIcon={app}\MusicSplit.exe
[Tasks]
Name: desktopicon; Description: "Create a desktop shortcut"; Flags: unchecked
[Files]
Source: "{#ReleaseStage}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "output\*,runtime\*,runtime-managed\*,experiments\*,*.ckpt,*.pth,*.pt,*.th,*.onnx,*.safetensors,*.bin,*.wav,*.flac,*.mp3"
[Icons]
Name: "{group}\MusicSplit"; Filename: "{app}\MusicSplit.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\MusicSplit"; Filename: "{app}\MusicSplit.exe"; WorkingDir: "{app}"; Tasks: desktopicon
