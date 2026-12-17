; Vibe Radio installer (Inno Setup). Built by Build-Setup.bat - you don't need to open this file.
#define AppName "Vibe Radio"
#define AppVersion "1.0.23"
; Absolute path to PowerShell (safer than relying on PATH)
#define PS "{sys}\WindowsPowerShell\v1.0\powershell.exe"
#ifndef StageDir
  #define StageDir "..\build\stage"
#endif

[Setup]
AppId={{8F2C6A51-3B7D-4E2A-9C41-5D7E2B9A1F60}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Vibe Radio
DefaultDirName=C:\Vibe Radio
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
DirExistsWarning=no
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist
OutputBaseFilename=VibeRadio-Setup
SetupIconFile=vibe.ico
UninstallDisplayIcon={app}\vibe.ico
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=no

[Messages]
WelcomeLabel2=This will install [name] on your computer.%n%nVibe Radio is a 24/7 internet radio station that plays from your own music library. It runs in the background and starts with Windows.%n%nAfter installing, you'll choose your music folders in the Vibe Radio admin page. Nothing is scanned until you do.
SelectDirDesc=Where should [name] be installed?
SelectDirLabel3=C:\Vibe Radio is recommended. Folders inside "Program Files" are locked by Windows, which makes it awkward to add station ID clips or edit the public page later.

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Dirs]
Name: "{app}\data"; Flags: uninsneveruninstall
Name: "{app}\backups"; Flags: uninsneveruninstall
Name: "{app}\station_ids"; Flags: uninsneveruninstall
Name: "{app}\show_clips"; Flags: uninsneveruninstall

[Files]
Source: "..\station\*.py"; DestDir: "{app}\station"; Flags: ignoreversion
Source: "..\web\*"; DestDir: "{app}\web"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\setup\service.ps1"; DestDir: "{app}\setup"; Flags: ignoreversion
Source: "..\station_ids\README.txt"; DestDir: "{app}\station_ids"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\VERSION"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\requirements.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "vibe.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\runtime\*"; DestDir: "{app}\runtime"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Vibe Radio"; Filename: "{app}\runtime\python\pythonw.exe"; Parameters: """{app}\station\launch.py"" admin"; WorkingDir: "{app}\station"; IconFilename: "{app}\vibe.ico"; Comment: "Open the Vibe Radio admin page"
Name: "{group}\Listen to Vibe Radio"; Filename: "{app}\runtime\python\pythonw.exe"; Parameters: """{app}\station\launch.py"" listen"; WorkingDir: "{app}\station"; IconFilename: "{app}\vibe.ico"; Comment: "Open the public player page"
Name: "{group}\Start station"; Filename: "{#PS}"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\setup\service.ps1"" -Action start"; IconFilename: "{app}\vibe.ico"
Name: "{group}\Stop station"; Filename: "{#PS}"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\setup\service.ps1"" -Action stop"; IconFilename: "{app}\vibe.ico"
Name: "{group}\Troubleshoot (run in a window)"; Filename: "{#PS}"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\setup\service.ps1"" -Action console"; IconFilename: "{app}\vibe.ico"
Name: "{group}\Vibe Radio folder"; Filename: "{app}"
Name: "{group}\Uninstall Vibe Radio"; Filename: "{uninstallexe}"; IconFilename: "{app}\vibe.ico"
Name: "{autodesktop}\Vibe Radio"; Filename: "{app}\runtime\python\pythonw.exe"; Parameters: """{app}\station\launch.py"" admin"; WorkingDir: "{app}\station"; IconFilename: "{app}\vibe.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\runtime\python\pythonw.exe"; Parameters: """{app}\station\launch.py"" admin"; WorkingDir: "{app}\station"; Description: "Open Vibe Radio now"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{#PS}"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\setup\service.ps1"" -Action unregister -Quiet"; Flags: runhidden waituntilterminated; RunOnceId: "UnregisterVibeRadio"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\station\__pycache__"

[Code]
// Stop a running station before files are replaced (upgrades / reinstalls).
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  rc: Integer;
  svc: String;
begin
  svc := ExpandConstant('{app}\setup\service.ps1');
  if FileExists(svc) then
    Exec(ExpandConstant('{#PS}'), '-NoProfile -ExecutionPolicy Bypass -File "' + svc + '" -Action stop -Quiet', '',
         SW_HIDE, ewWaitUntilTerminated, rc);
  Result := '';
end;

// After the files are copied: firewall rules + startup task. Shows an error if that fails.
procedure CurStepChanged(CurStep: TSetupStep);
var
  rc: Integer;
begin
  if CurStep = ssPostInstall then
  begin
    WizardForm.StatusLabel.Caption := 'Setting up the firewall and starting Vibe Radio...';
    if not Exec(ExpandConstant('{#PS}'),
                '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\setup\service.ps1') + '" -Action register -Quiet',
                '', SW_HIDE, ewWaitUntilTerminated, rc) or (rc <> 0) then
      SuppressibleMsgBox('Vibe Radio was installed, but setting it up to run in the background did not work.' + #13#10#13#10 +
        'The details are in:' + #13#10 + ExpandConstant('{app}\data\logs\setup-error.txt') + #13#10#13#10 +
        'You can still run it with Start menu > Vibe Radio > Troubleshoot (run in a window). ' +
        'Running this installer again retries the setup.',
        mbError, MB_OK, IDOK);
  end;
end;

// Ask whether to keep the library database, settings and backups.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
  begin
    if SuppressibleMsgBox('Keep your Vibe Radio data?' + #13#10#13#10 +
        'This is your settings, the analysis of your music library, play history, likes and backups. ' +
        'Keep it if you might install Vibe Radio again - otherwise your whole library has to be analyzed again.' + #13#10#13#10 +
        'Yes = keep it (recommended)      No = delete it' + #13#10#13#10 +
        'Your music files are never touched. Station ID clips you added are always kept.',
        mbConfirmation, MB_YESNO or MB_DEFBUTTON1, IDYES) = IDNO then
    begin
      DelTree(ExpandConstant('{app}\data'), True, True, True);
      DelTree(ExpandConstant('{app}\backups'), True, True, True);
      RemoveDir(ExpandConstant('{app}\station_ids'));
      RemoveDir(ExpandConstant('{app}'));
    end;
  end;
end;
