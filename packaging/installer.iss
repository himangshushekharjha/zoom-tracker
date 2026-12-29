; Zoom Tracker's installer, for Inno Setup 6.3 or newer. build.ps1 passes Version and Payload.
; It installs for the current user only. Recordings live apart, in %LOCALAPPDATA%\ZoomTrackerData.
#define AppName "Zoom Tracker"

[Setup]
; never change AppId: it is how a newer installer finds the installed copy
AppId={{F760B2F3-9E97-4E19-A9B2-25386DD2F985}
AppName={#AppName}
AppVersion={#Version}
DefaultDirName={localappdata}\Programs\ZoomTracker
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
; app.py --quit closes the app itself. Windows' Restart Manager could end a recorder in the middle of a session
CloseApplications=no
OutputBaseFilename=ZoomTrackerSetup
SetupIconFile={#Payload}\icon.ico
UninstallDisplayIcon={app}\icon.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

; an update must leave no module of the old version behind
[InstallDelete]
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\tools"
Type: filesandordirs; Name: "{app}\src"

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\tools\app.py"""; WorkingDir: "{app}"; IconFilename: "{app}\icon.ico"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\tools\app.py"""; WorkingDir: "{app}"; IconFilename: "{app}\icon.ico"

; Python writes files of its own next to the installed ones
[UninstallDelete]
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\tools"
Type: filesandordirs; Name: "{app}\src"

[Code]
const
  // app.py --quit exit codes
  SetupRecording = 3;
  SetupNotClosed = 4;

// Closes an idle installed app. Returns '' when the program may be replaced or removed, else why not.
function WhyNotNow: String;
var
  Code: Integer;
begin
  Result := '';
  if not FileExists(ExpandConstant('{app}\tools\app.py')) then
    exit;
  if not Exec(ExpandConstant('{app}\python\python.exe'), ExpandConstant('"{app}\tools\app.py" --quit'),
      ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code) then
    exit;  // a broken copy must still be repairable
  if Code = SetupRecording then
    Result := 'Zoom Tracker is recording or building a report. Press Stop in Zoom Tracker, wait for the report, then try again.'
  else if Code = SetupNotClosed then
    Result := 'Zoom Tracker is still running and could not be closed. Restart your PC, then try again.';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := WhyNotNow;
end;

function InitializeUninstall: Boolean;
var
  Why: String;
begin
  Why := WhyNotNow;
  Result := Why = '';
  if not Result then
    SuppressibleMsgBox(Why, mbError, MB_OK, IDOK);
end;

// Recordings go only on an explicit Yes; a silent uninstall never asks and keeps them.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Data: String;
begin
  if (CurUninstallStep <> usPostUninstall) or UninstallSilent then
    exit;
  Data := ExpandConstant('{localappdata}\ZoomTrackerData');
  if not DirExists(Data) then
    exit;
  if SuppressibleMsgBox('Also delete your recordings, reports and class lists?', mbConfirmation,
      MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
    if not DelTree(Data, True, True, True) then
      SuppressibleMsgBox('Some files could not be deleted. They are in ' + Data, mbError, MB_OK, IDOK);
end;
