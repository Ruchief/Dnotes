#ifndef SourceDir
  #error Supply SourceDir containing the Dnotes onedir payload
#endif
#ifndef OutputPath
  #error Supply OutputPath for the installer
#endif
#ifndef ReleaseVersion
  #error Supply ReleaseVersion matching pyproject.toml
#endif

[Setup]
AppId={{0E3FB631-B8B2-4DFF-8B0F-57973DDBBE39}
AppName=Dnotes
AppVersion={#ReleaseVersion}
VersionInfoVersion={#GetVersionNumbersString(SourceDir + "\Dnotes.exe")}
VersionInfoProductTextVersion={#ReleaseVersion}
VersionInfoTextVersion={#ReleaseVersion}
DefaultDirName={localappdata}\Programs\Dnotes
DefaultGroupName=Dnotes
SetupIconFile={#SourceDir}\_internal\dnotes\resources\Dnotes.ico
UninstallDisplayIcon={app}\Dnotes.exe
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutputPath}
OutputBaseFilename=Dnotes-{#ReleaseVersion}-windows-x64-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
DisableProgramGroupPage=yes
UsePreviousTasks=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "quicknote"; Description: "Create a desktop shortcut to make a new Dnotes note"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Icons]
Name: "{userprograms}\Dnotes"; Filename: "{app}\Dnotes.exe"; IconFilename: "{app}\_internal\dnotes\resources\Dnotes.ico"; AppUserModelID: "Dnotes.Desktop"
Name: "{userdesktop}\Dnotes"; Filename: "{app}\Dnotes.exe"; WorkingDir: "{app}"; Tasks: desktopicon; IconFilename: "{app}\_internal\dnotes\resources\Dnotes.ico"; AppUserModelID: "Dnotes.Desktop"
Name: "{userdesktop}\新建 Dnotes 笔记"; Filename: "{app}\Dnotes.exe"; Parameters: "--new-note"; WorkingDir: "{app}"; Tasks: quicknote; IconFilename: "{app}\_internal\dnotes\resources\Dnotes.ico"; AppUserModelID: "Dnotes.Desktop"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  InstalledApp, UserDatabase: String;
  ResultCode: Integer;
begin
  Result := '';
  InstalledApp := ExpandConstant('{app}\Dnotes.exe');
  UserDatabase := ExpandConstant('{localappdata}\Dnotes\notes.db');
  if FileExists(InstalledApp) and FileExists(UserDatabase) then
    if not Exec(InstalledApp, '--backup-only', '', SW_HIDE, ewWaitUntilTerminated, ResultCode)
       or (ResultCode <> 0) then
      Result := 'Dnotes could not back up the current notes. Close Dnotes and check free disk space before retrying.';
end;
