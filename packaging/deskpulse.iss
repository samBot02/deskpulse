; DeskPulse installer (Inno Setup 6). Built by .github/workflows/build.yml:
;   iscc /DAppVersion=1.2.3 packaging\deskpulse.iss
; It expects PyInstaller's output in dist\DeskPulse. Keep this file ASCII-only.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6F3E5C2A-8B1D-4E7A-9C40-DE5C9B1A7F21}
AppName=DeskPulse
AppVersion={#AppVersion}
AppPublisher=DeskPulse
AppPublisherURL=https://github.com/samBot02/deskpulse
AppSupportURL=https://github.com/samBot02/deskpulse/issues
AppUpdatesURL=https://github.com/samBot02/deskpulse-phone/releases
; per-user install: no admin prompt, same folder the old script installer used
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\DeskPulse
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
UninstallDisplayName=DeskPulse
UninstallDisplayIcon={app}\DeskPulse.exe
OutputDir=..\dist
OutputBaseFilename=DeskPulse-Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=yes

[Tasks]
Name: "startup"; Description: "Start DeskPulse when I sign in to Windows"
Name: "lively"; Description: "Set DeskPulse as my wallpaper (installs the free Lively Wallpaper app if needed)"

[Files]
Source: "..\dist\DeskPulse\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\lively\*"; DestDir: "{app}\lively"; Flags: ignoreversion
Source: "setup-lively.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "stop-deskpulse.ps1"; Flags: dontcopy

[InstallDelete]
; files left by the old install.ps1 (Python-script) install in the same folder
Type: files; Name: "{app}\server.py"
Type: files; Name: "{app}\credstore.py"
Type: files; Name: "{app}\requirements.txt"
Type: files; Name: "{app}\uninstall.ps1"
Type: files; Name: "{app}\uninstall.bat"
Type: files; Name: "{app}\README.md"
Type: files; Name: "{app}\LICENSE"
Type: filesandordirs; Name: "{app}\web"
Type: filesandordirs; Name: "{app}\__pycache__"
Type: filesandordirs; Name: "{app}\_internal"
Type: files; Name: "{userstartup}\Unread Wallpaper.lnk"
; old shortcuts pointed at pythonw + server.py; the Start menu one is re-created below for the exe,
; and the Startup one is replaced by a sign-in task ("--autostart on" below)
Type: files; Name: "{userstartup}\DeskPulse.lnk"
Type: files; Name: "{userprograms}\DeskPulse.lnk"

[UninstallDelete]
; only made when Windows refuses the sign-in task (see set_autostart in server.py)
Type: files; Name: "{userstartup}\DeskPulse.lnk"

[Icons]
Name: "{userprograms}\DeskPulse"; Filename: "{app}\DeskPulse.exe"; Parameters: "--open-settings"; Comment: "DeskPulse settings"
; File Explorer > right-click > Send to: sends the chosen files to your paired phone
Name: "{usersendto}\Phone (DeskPulse)"; Filename: "{app}\DeskPulse.exe"; Parameters: "--send-to-phone"; Comment: "Send to your phone with DeskPulse"

[Run]
; start at sign-in: a Task Scheduler task, which starts right away (the Startup folder waits a while)
Filename: "{app}\DeskPulse.exe"; Parameters: "--autostart on"; Flags: runhidden waituntilterminated; StatusMsg: "Setting DeskPulse to start when you sign in..."; Tasks: startup
Filename: "{app}\DeskPulse.exe"; Parameters: "--autostart off"; Flags: runhidden waituntilterminated; Tasks: not startup
Filename: "{app}\DeskPulse.exe"; Flags: nowait; StatusMsg: "Starting DeskPulse..."
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\setup-lively.ps1"""; Flags: runhidden waituntilterminated; StatusMsg: "Setting DeskPulse as your wallpaper (this can take a minute)..."; Tasks: lively
Filename: "{app}\DeskPulse.exe"; Parameters: "--open-settings"; Description: "Open DeskPulse settings to connect Gmail, Calendar and your city"; Flags: postinstall nowait unchecked

[UninstallRun]
Filename: "{app}\DeskPulse.exe"; Parameters: "--autostart off"; Flags: runhidden waituntilterminated; RunOnceId: "RemoveAutostart"
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\setup-lively.ps1"" -Remove"; Flags: runhidden waituntilterminated; RunOnceId: "RemoveWallpaper"
Filename: "{sys}\taskkill.exe"; Parameters: "/f /im DeskPulse.exe"; Flags: runhidden waituntilterminated; RunOnceId: "StopDeskPulse"

[Code]
procedure StopRunningCopies();
var
  Code: Integer;
begin
  // stops DeskPulse.exe, and the pythonw server.py of an older script install, so files can be replaced
  ExtractTemporaryFile('stop-deskpulse.ps1');
  Exec('powershell.exe', '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\stop-deskpulse.ps1') + '"',
       '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopRunningCopies();
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Code: Integer;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    if SuppressibleMsgBox('Also delete your DeskPulse settings, to-do list, saved Gmail password and paired phones?',
         mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
    begin
      DelTree(ExpandConstant('{userappdata}\DeskPulse'), True, True, True);
      Exec(ExpandConstant('{sys}\cmdkey.exe'), '/delete:DeskPulse:gmail', '', SW_HIDE, ewWaitUntilTerminated, Code);
      Exec(ExpandConstant('{sys}\cmdkey.exe'), '/delete:UnreadWallpaper:gmail', '', SW_HIDE, ewWaitUntilTerminated, Code);
      Exec(ExpandConstant('{sys}\cmdkey.exe'), '/delete:DeskPulse:phone-key', '', SW_HIDE, ewWaitUntilTerminated, Code);
    end;
  end;
end;
