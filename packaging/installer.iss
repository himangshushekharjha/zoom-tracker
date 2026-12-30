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
// Only exit code 0 goes ahead by itself. When it can't be told, the user decides; a silent run says no.
function WhyNotNow(Silent: Boolean): String;
var
  Code: Integer;
  Ran: Boolean;
begin
  Result := '';
  // Nothing installed: none of the program folders. Folders, not files: a part of an install, such as one that
  // RemoveOld left half deleted, must lead to the question below, and it can lack both python.exe and app.py
  if not DirExists(ExpandConstant('{app}\python')) and not DirExists(ExpandConstant('{app}\tools'))
      and not DirExists(ExpandConstant('{app}\src')) then
    exit;
  Ran := Exec(ExpandConstant('{app}\python\python.exe'), ExpandConstant('"{app}\tools\app.py" --quit'),
    ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code);
  if Ran and (Code = 0) then
    exit;
  if Ran and (Code = SetupRecording) then
    Result := 'Zoom Tracker is recording or building a report. Press Stop in Zoom Tracker, wait for the report, then try again.'
  else if Ran and (Code = SetupNotClosed) then
    Result := 'Zoom Tracker is still running and could not be closed. Restart your PC, then try again.'
  else
  begin
    Result := 'Could not check whether Zoom Tracker is recording, so nothing was changed.';
    if not Silent then
      if SuppressibleMsgBox('Couldn''t check whether Zoom Tracker is recording. Continue anyway?', mbConfirmation,
          MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
        Result := '';
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := WhyNotNow(WizardSilent);
end;

// An update must leave no module of the old version behind. [InstallDelete] would ignore a file it can't delete.
procedure RemoveOld(const Folder: String);
var
  Path: String;
begin
  Path := ExpandConstant('{app}\') + Folder;
  if DirExists(Path) then
    if not DelTree(Path, True, True, True) then
    begin
      SuppressibleMsgBox('The old version could not be removed from ' + Path + '. Restart your PC, then run this installer again.',
        mbCriticalError, MB_OK, IDOK);
      Abort;  // stops Setup here; RaiseException would put "Runtime error (at ...)" before the message
    end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
  begin
    RemoveOld('python');
    RemoveOld('tools');
    RemoveOld('src');
  end;
end;

// usUninstall comes after "Are you sure", and before anything is removed: Abort leaves everything as it was.
// Recordings go only on an explicit Yes; a silent uninstall never asks and keeps them.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Why, Data: String;
begin
  if CurUninstallStep = usUninstall then
  begin
    Why := WhyNotNow(UninstallSilent);
    if Why <> '' then
    begin
      SuppressibleMsgBox(Why, mbError, MB_OK, IDOK);
      Abort;
    end;
  end;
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
