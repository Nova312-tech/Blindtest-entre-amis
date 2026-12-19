#define AppName "Blind test"
#define AppVersion "2.3.1"
#define AppExeName "Blind test.exe"
#ifndef AppSourceDir
  #define AppSourceDir "build\windows\dist\Blind test"
#endif
#ifndef AppOutputDir
  #define AppOutputDir "build\windows\installer"
#endif

[Setup]
AppId={{9D023A8C-4EB6-4BFD-8EF7-C0B4F50E9E7D}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\Blind test
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir={#AppOutputDir}
OutputBaseFilename=Blind-test-v2-FR-Setup
WizardStyle=modern
UninstallDisplayName={#AppName}

[Tasks]
Name: "desktopicon"; Description: "Créer un raccourci sur le Bureau"; Flags: unchecked

[Files]
Source: "{#AppSourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "Lancer {#AppName}"; Flags: postinstall nowait skipifsilent

[Code]
const
  CleDesinstallation = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{9D023A8C-4EB6-4BFD-8EF7-C0B4F50E9E7D}_is1';

// Ferme tout ce qui tourne depuis ce dossier : le blind test (il n'a pas de fenêtre), son tunnel Cloudflare,
// une conversion FFmpeg. Le navigateur n'est pas touché. PowerShell 64 bits : seul à voir le chemin des
// programmes 64 bits.
procedure FermerProgrammesDe(Dossier: String);
var
  Chemin: String;
  Code: Integer;
begin
  if Dossier = '' then
    Exit;
  Chemin := AddBackslash(Dossier);
  StringChangeEx(Chemin, '''', '''''', True);
  Exec(ExpandConstant('{sysnative}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "Get-Process | Where-Object { $_.Path -and ' +
    '$_.Path.StartsWith(''' + Chemin + ''', [StringComparison]::OrdinalIgnoreCase) } | Stop-Process -Force"',
    '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

// Avant d'installer : ferme le blind test ouvert, puis désinstalle l'ancienne version (plus aucun fichier
// périmé). Les blind tests, l'historique et les comptes, rangés dans %LOCALAPPDATA%\BlindTest, sont gardés.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Desinstallateur, AncienDossier: String;
  Code, Tours: Integer;
begin
  Result := '';
  Desinstallateur := '';
  AncienDossier := '';
  if RegQueryStringValue(HKCU, CleDesinstallation, 'UninstallString', Desinstallateur) then
  begin
    Desinstallateur := RemoveQuotes(Desinstallateur);
    AncienDossier := ExtractFileDir(Desinstallateur);
  end;
  FermerProgrammesDe(WizardDirValue);
  if (AncienDossier <> '') and (CompareText(AncienDossier, WizardDirValue) <> 0) then
    FermerProgrammesDe(AncienDossier);
  Sleep(500);
  if (Desinstallateur <> '') and FileExists(Desinstallateur) then
  begin
    Exec(Desinstallateur, '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '', SW_HIDE, ewWaitUntilTerminated, Code);
    // le désinstallateur se relance depuis le dossier temporaire : on attend qu'il ait vraiment fini
    Tours := 0;
    while (FileExists(Desinstallateur) or RegKeyExists(HKCU, CleDesinstallation)) and (Tours < 120) do
    begin
      Sleep(250);
      Tours := Tours + 1;
    end;
  end;
end;
