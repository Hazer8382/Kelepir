; Kelepir Radar - Windows installer (Inno Setup 6), release 1.1.
;
; Built by build-installer.ps1 (do not compile by hand without a stage):
;   ISCC /DAppVersion=<x.y.z> /DStageDir=<repo>\build\windows-installer\stage /DOutputDir=<repo>\dist KelepirRadar.iss
; The build script compiles a UTF-8-with-BOM copy of this file (Turkish text).
;
; Per-user install without admin rights: {localappdata}\KelepirRadar, bundled Python 3.12 in
; {app}\python, sources in {app}\src. A custom page "Veri klasörü" (default {userdocs}\KelepirRadar,
; min 2 GB free = blocks, < 5 GB = warning) is written into {app}\kelepir-launcher.json
; (schema of kelepir.ops.launcher: data_dir, port, host, autostart).
;
; Command line (besides the standard Inno switches /SILENT /VERYSILENT /SUPPRESSMSGBOXES /DIR= /TASKS=):
;   /DATADIR=<folder>   data folder (silent installs; also preselects it on the page)
;   /PORT=<n>           app port written to kelepir-launcher.json (default: keep / 8765)
; Upgrade: run a newer Setup over it; data folder and kelepir-launcher.json are kept.
; Uninstall: removes the app, asks before deleting the data folder (default: keep; silent: keep).

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef StageDir
  #define StageDir "..\..\..\..\build\windows-installer\stage"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\..\..\dist"
#endif
#define AppName "Kelepir Radar"

[Setup]
AppId={{427B147E-8ABF-4FB8-9B24-5F18CFEA0A7C}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Kelepir Radar
VersionInfoVersion={#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} Kurulum
DefaultDirName={localappdata}\KelepirRadar
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
UsePreviousAppDir=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutputDir}
OutputBaseFilename=KelepirRadar-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
SetupIconFile={#StageDir}\app\kelepir.ico
UninstallDisplayIcon={app}\kelepir.ico
UninstallDisplayName={#AppName}
; The app is stopped by durdur.ps1 (PrepareToInstall / uninstall) instead of the Restart Manager.
CloseApplications=no
RestartApplications=no
; No automatic %TEMP% log (~9 MB, every file is listed); /LOG="<file>" still writes one on request.
SetupLogging=no
ShowLanguageDialog=auto

[Languages]
Name: "tr"; MessagesFile: "compiler:Languages\Turkish.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[Messages]
tr.FinishedLabel=Kelepir Radar bilgisayarınıza kuruldu.%n%nİlk açılışta tarayıcıda kurulum sihirbazı (/kurulum) açılır. Gözcü tarayıcı eklentisi için Başlat menüsündeki "Gözcü eklentisi klasörü" kısayoluna bakın.
en.FinishedLabel=Kelepir Radar has been installed.%n%nThe first start opens the setup wizard (/kurulum) in your browser. For the Gözcü browser extension see the Start-menu shortcut "Gözcü eklentisi klasörü".

[CustomMessages]
tr.TaskStartMenu=Başlat menüsüne ekle
en.TaskStartMenu=Add to the Start menu
tr.TaskAutostart=Windows açılınca başlat (arka planda, tarayıcı açmadan)
en.TaskAutostart=Start with Windows (in the background, no browser)
tr.TaskGroup=Kısayollar ve başlangıç:
en.TaskGroup=Shortcuts and start-up:
tr.LaunchApp=Kelepir Radar'ı başlat ve kurulum sihirbazını aç
en.LaunchApp=Start Kelepir Radar and open the setup wizard
tr.StopApp=Kelepir Radar'ı durdur
en.StopApp=Stop Kelepir Radar
tr.ExtensionFolder=Gözcü eklentisi klasörü
en.ExtensionFolder=Gözcü extension folder
tr.ExtensionFolderNote=Chrome: chrome://extensions → Geliştirici modu → Paketlenmemiş öğe yükle → bu klasör
en.ExtensionFolderNote=Chrome: chrome://extensions → Developer mode → Load unpacked → this folder
tr.ExtensionHowTo=Gözcü eklentisi nasıl yüklenir
en.ExtensionHowTo=How to load the Gözcü extension
tr.SetupDocs=Kurulum belgeleri
en.SetupDocs=Setup documents
tr.ConsoleStart=Kelepir Radar (pencereli, sorun giderme)
en.ConsoleStart=Kelepir Radar (with console, troubleshooting)
tr.DataPageTitle=Veri klasörü
en.DataPageTitle=Data folder
tr.DataPageSub=Kelepir Radar verilerini nereye kaydetsin?
en.DataPageSub=Where should Kelepir Radar keep its data?
tr.DataPageDesc=Veritabanı, ilan ekran görüntüleri, yedekler, ayarlarınız (profile.yaml) ve gizli anahtarlar (secrets.yaml) bu klasörde durur. En az 2 GB boş yer gerekir, 5 GB önerilir. Kaldırma ve güncelleme bu klasöre dokunmaz.
en.DataPageDesc=The database, listing screenshots, backups, your settings (profile.yaml) and secret keys (secrets.yaml) live in this folder. At least 2 GB free space is required, 5 GB recommended. Uninstalling and upgrading leave this folder alone.
tr.DataErrEmpty=Bir veri klasörü seçin.
en.DataErrEmpty=Choose a data folder.
tr.DataErrRelative=Veri klasörü tam bir yol olmalı (ör. C:\Users\...\Documents\KelepirRadar).
en.DataErrRelative=The data folder must be a full path (e.g. C:\Users\...\Documents\KelepirRadar).
tr.DataErrRoot=Veri klasörü bir sürücünün kökü olamaz; içinde bir klasör seçin (ör. D:\KelepirRadar).
en.DataErrRoot=The data folder cannot be the root of a drive; choose a folder on it (e.g. D:\KelepirRadar).
tr.DataErrInApp=Veri klasörü program klasörüyle (%1) iç içe olamaz: güncelleme ve kaldırma program klasörünü değiştirir.
en.DataErrInApp=The data folder cannot overlap the program folder (%1): upgrades and uninstall change the program folder.
tr.DataErrDrive=%1 sürücüsüne ulaşılamıyor.
en.DataErrDrive=Drive %1 is not reachable.
tr.DataErrSpace=Bu sürücüde yalnızca %1 boş yer var; en az 2 GB gerekir. Başka bir sürücü seçin ya da yer açın.
en.DataErrSpace=Only %1 free on this drive; at least 2 GB is required. Choose another drive or free some space.
tr.DataWarnSpace=Bu sürücüde %1 boş yer var. Çalışır, ama ekran görüntüleri ve yedekler için en az 5 GB önerilir.%n%nYine de bu klasör kullanılsın mı?
en.DataWarnSpace=This drive has %1 free. It works, but at least 5 GB is recommended for screenshots and backups.%n%nUse this folder anyway?
tr.AskDeleteData=Kelepir Radar kaldırılıyor. Veri klasörü de silinsin mi?%n%n%1%n%nİçinde veritabanı, ekran görüntüleri, yedekler, ayarlar ve gizli anahtarlar var. "Hayır" (önerilen) derseniz klasör kalır; yeniden kurduğunuzda aynı verilerle devam edersiniz.
en.AskDeleteData=Also delete the data folder?%n%n%1%n%nIt holds the database, screenshots, backups, settings and secret keys. Choose "No" (recommended) to keep it; a new install continues with the same data.
tr.DataNotDeleted=Veri klasörü güvenlik nedeniyle otomatik silinmedi (Kelepir Radar'a ait görünmüyor ya da kişisel bir klasör):%n%1%n%nGerekirse elle silin.
en.DataNotDeleted=For safety the data folder was not deleted automatically (it does not look like a Kelepir Radar folder or is a personal folder):%n%1%n%nDelete it by hand if needed.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:TaskGroup}"
Name: "startmenu"; Description: "{cm:TaskStartMenu}"; GroupDescription: "{cm:TaskGroup}"
Name: "autostart"; Description: "{cm:TaskAutostart}"; GroupDescription: "{cm:TaskGroup}"; Flags: unchecked

[InstallDelete]
; Upgrade: replace the program folders as a whole so files removed in a newer version do not linger.
; Data never lives here (the data folder is checked not to overlap {app}).
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\src"
Type: filesandordirs; Name: "{app}\config"
Type: filesandordirs; Name: "{app}\extension"
Type: filesandordirs; Name: "{app}\docs"
Type: filesandordirs; Name: "{app}\tools"

[Files]
Source: "{#StageDir}\app\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{sys}\wscript.exe"; Parameters: """{app}\baslat.vbs"""; WorkingDir: "{app}"; IconFilename: "{app}\kelepir.ico"; Comment: "{cm:LaunchApp}"; Tasks: startmenu
Name: "{group}\{cm:StopApp}"; Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\durdur.ps1"""; WorkingDir: "{app}"; IconFilename: "{sys}\shell32.dll"; IconIndex: 27; Tasks: startmenu
Name: "{group}\{cm:ExtensionFolder}"; Filename: "{app}\extension"; Comment: "{cm:ExtensionFolderNote}"; Tasks: startmenu
Name: "{group}\{cm:ExtensionHowTo}"; Filename: "{app}\extension\EKLENTIYI-YUKLE.txt"; Tasks: startmenu
Name: "{group}\{cm:SetupDocs}"; Filename: "{app}\docs\kurulum"; Tasks: startmenu
Name: "{group}\{cm:ConsoleStart}"; Filename: "{app}\baslat.cmd"; WorkingDir: "{app}"; IconFilename: "{app}\kelepir.ico"; Tasks: startmenu
Name: "{group}\{cm:UninstallProgram,{#AppName}}"; Filename: "{uninstallexe}"; Tasks: startmenu
Name: "{userdesktop}\{#AppName}"; Filename: "{sys}\wscript.exe"; Parameters: """{app}\baslat.vbs"""; WorkingDir: "{app}"; IconFilename: "{app}\kelepir.ico"; Comment: "{cm:LaunchApp}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "KelepirRadar"; ValueData: """{sys}\wscript.exe"" ""{app}\baslat.vbs"" --no-browser"; Flags: uninsdeletevalue; Tasks: autostart
Root: HKCU; Subkey: "Software\KelepirRadar"; ValueType: string; ValueName: "DataDir"; ValueData: "{code:GetDataDir}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\KelepirRadar"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}"

[Run]
Filename: "{sys}\wscript.exe"; Parameters: """{app}\baslat.vbs"""; WorkingDir: "{app}"; Description: "{cm:LaunchApp}"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
; Created after installation (launcher file, runtime caches); the data folder is handled in [Code].
Type: files; Name: "{app}\kelepir-launcher.json"
Type: files; Name: "{app}\.kelepir-launcher-*.tmp"
Type: files; Name: "{app}\launcher.env"
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\src"
Type: filesandordirs; Name: "{app}\config"
Type: filesandordirs; Name: "{app}\extension"
Type: filesandordirs; Name: "{app}\docs"
Type: filesandordirs; Name: "{app}\tools"
Type: dirifempty; Name: "{app}"

[Code]
const
  MinFreeMB = 2048;
  RecommendedFreeMB = 5120;
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  RunValue = 'KelepirRadar';
  AppKey = 'Software\KelepirRadar';

var
  DataPage: TInputDirWizardPage;
  DataPageInitialized: Boolean;
  DataDirValue: String;
  UninstallDataDir: String;
  UninstallDeleteData: Boolean;

{ ------------------------------------------------------------------ helpers }

{ kelepir-launcher.json is UTF-8 (written by Python with ensure_ascii=False). }
function Utf8ToStr(const S: AnsiString): String;
var
  I, N, C, Extra: Integer;
  B: Integer;
begin
  Result := '';
  N := Length(S);
  I := 1;
  while I <= N do
  begin
    B := Ord(S[I]);
    if B < $80 then begin C := B; Extra := 0; end
    else if (B and $E0) = $C0 then begin C := B and $1F; Extra := 1; end
    else if (B and $F0) = $E0 then begin C := B and $0F; Extra := 2; end
    else if (B and $F8) = $F0 then begin C := B and $07; Extra := 3; end
    else begin C := $FFFD; Extra := 0; end;
    I := I + 1;
    while (Extra > 0) and (I <= N) do
    begin
      C := (C shl 6) or (Ord(S[I]) and $3F);
      I := I + 1;
      Extra := Extra - 1;
    end;
    if C > $FFFF then
    begin
      C := C - $10000;
      Result := Result + Chr($D800 + (C shr 10)) + Chr($DC00 + (C and $3FF));
    end
    else
      Result := Result + Chr(C);
  end;
end;

{ Value of a top-level string key of a small JSON object ('' when missing, null or not a string). }
function JsonStringValue(const Json, Key: String): String;
var
  P, I, N: Integer;
begin
  Result := '';
  P := Pos('"' + Key + '"', Json);
  if P = 0 then exit;
  I := P + Length(Key) + 2;
  N := Length(Json);
  while (I <= N) and ((Json[I] = ' ') or (Json[I] = #9) or (Json[I] = #13) or (Json[I] = #10) or (Json[I] = ':')) do
    I := I + 1;
  if (I > N) or (Json[I] <> '"') then exit;
  I := I + 1;
  while I <= N do
  begin
    if Json[I] = '"' then exit;
    if (Json[I] = '\') and (I < N) then
    begin
      I := I + 1;
      case Json[I] of
        'n': Result := Result + #10;
        't': Result := Result + #9;
        'r': Result := Result + #13;
        'b', 'f': Result := Result;
        'u':
          begin
            Result := Result + Chr(StrToIntDef('$' + Copy(Json, I + 1, 4), 63));
            I := I + 4;
          end;
      else
        Result := Result + Json[I];
      end;
    end
    else
      Result := Result + Json[I];
    I := I + 1;
  end;
  Result := '';
end;

function JsonEscape(const S: String): String;
var
  I, C: Integer;
begin
  Result := '';
  for I := 1 to Length(S) do
  begin
    C := Ord(S[I]);
    if S[I] = '\' then Result := Result + '\\'
    else if S[I] = '"' then Result := Result + '\"'
    else if (C < 32) or (C > 126) then Result := Result + '\u' + Format('%.4x', [C])
    else Result := Result + S[I];
  end;
end;

function ReadLauncherDataDir(const AppDir: String): String;
var
  Raw: AnsiString;
begin
  Result := '';
  if (AppDir <> '') and LoadStringFromFile(AddBackslash(AppDir) + 'kelepir-launcher.json', Raw) then
    Result := Trim(JsonStringValue(Utf8ToStr(Raw), 'data_dir'));
end;

function NormalizeDir(const Dir: String): String;
begin
  Result := Trim(Dir);
  if Length(Result) > 3 then Result := RemoveBackslash(Result);
end;

function FormatGB(Bytes: Int64): String;
var
  Tenths: Int64;
begin
  Tenths := Bytes div 107374182;
  Result := IntToStr(Tenths div 10) + ',' + IntToStr(Tenths mod 10) + ' GB';
end;

function InitialDataDir: String;
begin
  Result := ExpandConstant('{param:DATADIR|}');
  if Result = '' then Result := GetPreviousData('DataDir', '');
  if Result = '' then Result := ExpandConstant('{userdocs}\KelepirRadar');
  Result := NormalizeDir(Result);
end;

function ChosenDataDir: String;
begin
  if WizardSilent then
  begin
    Result := ExpandConstant('{param:DATADIR|}');
    if Result = '' then Result := ReadLauncherDataDir(ExpandConstant('{app}'));
    if Result = '' then Result := InitialDataDir;
  end
  else
    Result := DataPage.Values[0];
  Result := NormalizeDir(Result);
end;

function GetDataDir(Param: String): String;
begin
  Result := DataDirValue;
end;

function IsInside(const Inner, Outer: String): Boolean;
begin
  Result := Pos(Lowercase(AddBackslash(Outer)), Lowercase(AddBackslash(Inner))) = 1;
end;

{ '' = usable. Warning <> '' = usable, but less than the recommended free space. }
function CheckDataDir(const Dir: String; var Warning: String): String;
var
  Drive: String;
  FreeBytes, TotalBytes: Int64;
begin
  Result := '';
  Warning := '';
  if Dir = '' then begin Result := CustomMessage('DataErrEmpty'); exit; end;
  if not (((Length(Dir) >= 3) and (Dir[2] = ':') and (Dir[3] = '\')) or (Copy(Dir, 1, 2) = '\\')) then
  begin
    Result := CustomMessage('DataErrRelative');
    exit;
  end;
  Drive := ExtractFileDrive(Dir);
  if CompareText(AddBackslash(Dir), AddBackslash(Drive)) = 0 then
  begin
    Result := CustomMessage('DataErrRoot');
    exit;
  end;
  if IsInside(Dir, WizardDirValue) or IsInside(WizardDirValue, Dir) then
  begin
    Result := FmtMessage(CustomMessage('DataErrInApp'), [WizardDirValue]);
    exit;
  end;
  if not GetSpaceOnDisk64(AddBackslash(Drive), FreeBytes, TotalBytes) then
  begin
    Result := FmtMessage(CustomMessage('DataErrDrive'), [Drive]);
    exit;
  end;
  if FreeBytes div 1048576 < MinFreeMB then
  begin
    Result := FmtMessage(CustomMessage('DataErrSpace'), [FormatGB(FreeBytes)]);
    exit;
  end;
  if FreeBytes div 1048576 < RecommendedFreeMB then
    Warning := FmtMessage(CustomMessage('DataWarnSpace'), [FormatGB(FreeBytes)]);
end;

procedure StopRunningApp(const AppDir: String);
var
  Script: String;
  Code: Integer;
begin
  Script := AddBackslash(AppDir) + 'durdur.ps1';
  if not FileExists(Script) then exit;
  if Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
          '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + Script + '"',
          AppDir, SW_HIDE, ewWaitUntilTerminated, Code) then
    Log('durdur.ps1 bitti, kod ' + IntToStr(Code))
  else
    Log('durdur.ps1 calistirilamadi: ' + SysErrorMessage(Code));
end;

procedure WriteLauncherConfigFallback(const AppDir, DataDir, Port: String; Autostart: Boolean);
var
  Text, AutoText: String;
begin
  if Autostart then AutoText := 'true' else AutoText := 'false';
  Text := '{' + #10 +
          '  "data_dir": "' + JsonEscape(DataDir) + '",' + #10 +
          '  "port": ' + Port + ',' + #10 +
          '  "host": "127.0.0.1",' + #10 +
          '  "autostart": ' + AutoText + #10 +
          '}' + #10;
  if SaveStringToFile(AddBackslash(AppDir) + 'kelepir-launcher.json', Text, False) then
    Log('kelepir-launcher.json yedek yolla yazildi')
  else
    Log('kelepir-launcher.json YAZILAMADI');
end;

procedure WriteLauncherConfig;
var
  AppDir, Params, Port, AutoFlag: String;
  Code: Integer;
  Autostart: Boolean;
begin
  AppDir := ExpandConstant('{app}');
  Autostart := WizardIsTaskSelected('autostart');
  if Autostart then AutoFlag := '1' else AutoFlag := '0';
  Params := '-I "' + AppDir + '\tools\launcher_config.py" --root "' + AppDir + '" --data-dir "' + DataDirValue + '" --autostart ' + AutoFlag;
  Port := Trim(ExpandConstant('{param:PORT|}'));
  if Port <> '' then
  begin
    Port := IntToStr(StrToIntDef(Port, 8765));
    Params := Params + ' --port ' + Port;
  end;
  if Exec(AppDir + '\python\python.exe', Params, AppDir, SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0) then
    Log('kelepir-launcher.json yazildi (launcher_config.py)')
  else
  begin
    Log('launcher_config.py basarisiz (kod ' + IntToStr(Code) + '); yedek yol');
    if Port = '' then Port := '8765';
    WriteLauncherConfigFallback(AppDir, DataDirValue, Port, Autostart);
  end;
end;

{ ------------------------------------------------------------------ setup events }

procedure InitializeWizard;
begin
  DataPage := CreateInputDirPage(wpSelectDir, CustomMessage('DataPageTitle'), CustomMessage('DataPageSub'),
    CustomMessage('DataPageDesc'), False, 'KelepirRadar');
  DataPage.Add('');
  DataPage.Values[0] := InitialDataDir;
  DataPageInitialized := False;
end;

procedure CurPageChanged(CurPageID: Integer);
var
  Existing: String;
begin
  if (CurPageID = DataPage.ID) and not DataPageInitialized then
  begin
    DataPageInitialized := True;
    { Upgrade: preselect the folder the app really uses (the wizard may have changed it). }
    if ExpandConstant('{param:DATADIR|}') = '' then
    begin
      Existing := ReadLauncherDataDir(WizardDirValue);
      if Existing <> '' then DataPage.Values[0] := Existing;
    end;
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Err, Warn: String;
begin
  Result := True;
  if CurPageID = DataPage.ID then
  begin
    Err := CheckDataDir(NormalizeDir(DataPage.Values[0]), Warn);
    if Err <> '' then
    begin
      SuppressibleMsgBox(Err, mbCriticalError, MB_OK, IDOK);
      Result := False;
    end
    else if Warn <> '' then
      Result := SuppressibleMsgBox(Warn, mbConfirmation, MB_YESNO, IDYES) = IDYES;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Warn: String;
begin
  DataDirValue := ChosenDataDir;
  Result := CheckDataDir(DataDirValue, Warn);
  if Result <> '' then
  begin
    Log('Veri klasoru kullanilamaz: ' + Result);
    exit;
  end;
  if Warn <> '' then Log('Uyari: ' + Warn);
  Log('Veri klasoru: ' + DataDirValue);
  { Upgrade: stop the running app so its files can be replaced. }
  StopRunningApp(ExpandConstant('{app}'));
end;

procedure RegisterPreviousData(PreviousDataKey: Integer);
begin
  SetPreviousData(PreviousDataKey, 'DataDir', DataDirValue);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    if not ForceDirectories(DataDirValue) then Log('Veri klasoru olusturulamadi: ' + DataDirValue);
    WriteLauncherConfig;
    if not WizardIsTaskSelected('autostart') then
      RegDeleteValue(HKEY_CURRENT_USER, RunKey, RunValue);
  end;
end;

{ ------------------------------------------------------------------ uninstall events }

{ Delete the data folder only when it clearly belongs to Kelepir Radar and is not a personal folder. }
function SafeToDeleteData(const Dir: String): Boolean;
var
  L: String;
begin
  Result := False;
  if Length(Dir) <= 3 then exit;
  if CompareText(AddBackslash(Dir), AddBackslash(ExtractFileDrive(Dir))) = 0 then exit;
  L := Lowercase(RemoveBackslash(Dir));
  if (L = Lowercase(RemoveBackslash(ExpandConstant('{userdocs}')))) or
     (L = Lowercase(RemoveBackslash(ExpandConstant('{%USERPROFILE}')))) or
     (L = Lowercase(RemoveBackslash(ExpandConstant('{userdesktop}')))) or
     (L = Lowercase(RemoveBackslash(ExpandConstant('{localappdata}')))) or
     (L = Lowercase(RemoveBackslash(ExpandConstant('{userappdata}')))) then exit;
  Result := (Pos('kelepir', Lowercase(ExtractFileName(RemoveBackslash(Dir)))) > 0) or
            FileExists(AddBackslash(Dir) + 'kelepir.db') or
            FileExists(AddBackslash(Dir) + 'profile.yaml');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  AppDir: String;
begin
  AppDir := ExpandConstant('{app}');
  if CurUninstallStep = usUninstall then
  begin
    StopRunningApp(AppDir);
    RegDeleteValue(HKEY_CURRENT_USER, RunKey, RunValue);
    UninstallDataDir := ReadLauncherDataDir(AppDir);
    if UninstallDataDir = '' then
      if not RegQueryStringValue(HKEY_CURRENT_USER, AppKey, 'DataDir', UninstallDataDir) then
        UninstallDataDir := '';
    UninstallDataDir := NormalizeDir(UninstallDataDir);
    UninstallDeleteData := False;
    if (UninstallDataDir <> '') and DirExists(UninstallDataDir) then
      UninstallDeleteData := SuppressibleMsgBox(FmtMessage(CustomMessage('AskDeleteData'), [UninstallDataDir]),
        mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES;
    Log('Veri klasoru: ' + UninstallDataDir + ', silinsin: ' + IntToStr(Ord(UninstallDeleteData)));
  end;
  if (CurUninstallStep = usPostUninstall) and UninstallDeleteData then
  begin
    if SafeToDeleteData(UninstallDataDir) then
    begin
      if not DelTree(UninstallDataDir, True, True, True) then
        Log('Veri klasoru tamamen silinemedi: ' + UninstallDataDir);
    end
    else
      SuppressibleMsgBox(FmtMessage(CustomMessage('DataNotDeleted'), [UninstallDataDir]), mbInformation, MB_OK, IDOK);
  end;
end;
