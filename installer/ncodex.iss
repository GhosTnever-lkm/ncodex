; Ncodex v2.3.0 — Single-File Windows Installer (Inno Setup 6)
; Per-user install (no admin required), bundled portable Python 3.12,
; native Rust WebView2 shell + Skydive Overlay 2.0, 12 languages, clean uninstall.

#ifndef MyAppVersion
  #define MyAppVersion "2.3.0"
#endif
#ifndef StageDir
  #define StageDir "..\build\stage-win"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

[Setup]
AppId={{8F3B9A2E-6E12-4F55-9A8C-0C0DE2000001}
AppName=Ncodex
AppVersion={#MyAppVersion}
AppVerName=Ncodex {#MyAppVersion}
AppPublisher=GhosTnever-lkm
AppPublisherURL=https://github.com/GhosTnever-lkm/ncodex
DefaultDirName={localappdata}\Programs\Ncodex
DefaultGroupName=Ncodex
AllowNoIcons=yes
LicenseFile={#StageDir}\LICENSE
OutputDir={#OutputDir}
OutputBaseFilename=Ncodex-Setup-{#MyAppVersion}-x64
SetupIconFile={#StageDir}\app\ncodex.ico
UninstallDisplayIcon={app}\app\ncodex.ico
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
DisableProgramGroupPage=yes
ChangesEnvironment=yes
CloseApplications=yes
RestartApplications=no
ShowLanguageDialog=auto
LanguageDetectionMethod=uilanguage

[Languages]
Name: "en";    MessagesFile: "compiler:Default.isl"
Name: "ru";    MessagesFile: "compiler:Languages\Russian.isl"
Name: "uk";    MessagesFile: "compiler:Languages\Ukrainian.isl"
Name: "de";    MessagesFile: "compiler:Languages\German.isl"
Name: "fr";    MessagesFile: "compiler:Languages\French.isl"
Name: "es";    MessagesFile: "compiler:Languages\Spanish.isl"
Name: "ptBR";  MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"
Name: "pl";    MessagesFile: "compiler:Languages\Polish.isl"
Name: "tr";    MessagesFile: "compiler:Languages\Turkish.isl"
Name: "zhCN";  MessagesFile: "Languages\ChineseSimplified.isl"
Name: "ja";    MessagesFile: "compiler:Languages\Japanese.isl"
Name: "ko";    MessagesFile: "compiler:Languages\Korean.isl"

[CustomMessages]
en.TaskDesktop=Create a desktop shortcut
en.TaskAutostart=Start Ncodex silently in background at Windows sign-in
en.TaskPath=Add ncodex CLI command to user PATH
en.TaskCloudflared=Install cloudflared via winget (for quick tunnels)
en.RunAfter=Launch Ncodex panel now
en.RemoveData=Also remove your Ncodex configuration, tokens, and history?

ru.TaskDesktop=Создать ярлык на рабочем столе
ru.TaskAutostart=Запускать Ncodex в фоне при входе в Windows
ru.TaskPath=Добавить команду ncodex в пользовательский PATH
ru.TaskCloudflared=Установить cloudflared через winget (для quick tunnel)
ru.RunAfter=Открыть панель Ncodex сейчас
ru.RemoveData=Также удалить настройки, токены и историю Ncodex?

uk.TaskDesktop=Створити ярлик на робочому столі
uk.TaskAutostart=Запускати Ncodex у фоні під час входу в Windows
uk.TaskPath=Додати команду ncodex до PATH користувача
uk.TaskCloudflared=Встановити cloudflared через winget (для quick tunnel)
uk.RunAfter=Відкрити панель Ncodex зараз
uk.RemoveData=Також видалити налаштування, токени та історію Ncodex?

de.TaskDesktop=Desktop-Verknüpfung erstellen
de.TaskAutostart=Ncodex beim Windows-Start im Hintergrund starten
de.TaskPath=ncodex-CLI zum Benutzer-PATH hinzufügen
de.TaskCloudflared=cloudflared per winget installieren (Quick-Tunnel)
de.RunAfter=Ncodex-Panel jetzt öffnen
de.RemoveData=Auch Ncodex-Konfiguration, Tokens und Verlauf entfernen?

fr.TaskDesktop=Créer un raccourci sur le bureau
fr.TaskAutostart=Lancer Ncodex en arrière-plan à l'ouverture de session
fr.TaskPath=Ajouter la commande ncodex au PATH utilisateur
fr.TaskCloudflared=Installer cloudflared via winget (tunnel rapide)
fr.RunAfter=Ouvrir le panneau Ncodex maintenant
fr.RemoveData=Supprimer aussi la configuration, les jetons et l'historique Ncodex ?

es.TaskDesktop=Crear un acceso directo en el escritorio
es.TaskAutostart=Iniciar Ncodex en segundo plano al iniciar Windows
es.TaskPath=Añadir el comando ncodex al PATH del usuario
es.TaskCloudflared=Instalar cloudflared mediante winget (túnel rápido)
es.RunAfter=Abrir el panel de Ncodex ahora
es.RemoveData=¿Eliminar también la configuración, tokens e historial de Ncodex?

ptBR.TaskDesktop=Criar atalho na área de trabalho
ptBR.TaskAutostart=Iniciar o Ncodex em segundo plano ao entrar no Windows
ptBR.TaskPath=Adicionar o comando ncodex ao PATH do usuário
ptBR.TaskCloudflared=Instalar cloudflared via winget (túnel rápido)
ptBR.RunAfter=Abrir o painel do Ncodex agora
ptBR.RemoveData=Remover também a configuração, tokens e histórico do Ncodex?

pl.TaskDesktop=Utwórz skrót na pulpicie
pl.TaskAutostart=Uruchamiaj Ncodex w tle przy logowaniu do Windows
pl.TaskPath=Dodaj polecenie ncodex do PATH użytkownika
pl.TaskCloudflared=Zainstaluj cloudflared przez winget (szybki tunel)
pl.RunAfter=Otwórz panel Ncodex teraz
pl.RemoveData=Usunąć również konfigurację, tokeny i historię Ncodex?

tr.TaskDesktop=Masaüstü kısayolu oluştur
tr.TaskAutostart=Windows açılışında Ncodex'i arka planda başlat
tr.TaskPath=ncodex komutunu kullanıcı PATH'ine ekle
tr.TaskCloudflared=winget ile cloudflared kur (hızlı tünel)
tr.RunAfter=Ncodex panelini şimdi aç
tr.RemoveData=Ncodex yapılandırması, belirteçleri ve geçmişi de silinsin mi?

zhCN.TaskDesktop=创建桌面快捷方式
zhCN.TaskAutostart=登录 Windows 时在后台静默启动 Ncodex
zhCN.TaskPath=将 ncodex 命令添加到用户 PATH
zhCN.TaskCloudflared=通过 winget 安装 cloudflared（快速隧道）
zhCN.RunAfter=立即打开 Ncodex 面板
zhCN.RemoveData=同时删除您的 Ncodex 配置、令牌和历史记录？

ja.TaskDesktop=デスクトップにショートカットを作成
ja.TaskAutostart=Windows サインイン時に Ncodex をバックグラウンドで起動
ja.TaskPath=ユーザー PATH に ncodex コマンドを追加
ja.TaskCloudflared=winget で cloudflared をインストール（クイックトンネル用）
ja.RunAfter=今すぐ Ncodex パネルを開く
ja.RemoveData=Ncodex の設定、トークン、履歴も削除しますか？

ko.TaskDesktop=바탕 화면 바로 가기 만들기
ko.TaskAutostart=Windows 로그인 시 백그라운드에서 Ncodex 자동 시작
ko.TaskPath=사용자 PATH에 ncodex 명령 추가
ko.TaskCloudflared=winget으로 cloudflared 설치 (빠른 터널용)
ko.RunAfter=지금 Ncodex 패널 열기
ko.RemoveData=Ncodex 설정, 토큰 및 기록도 삭제하시겠습니까?

[Tasks]
Name: "desktopicon"; Description: "{cm:TaskDesktop}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "autostart"; Description: "{cm:TaskAutostart}"
Name: "addpath"; Description: "{cm:TaskPath}"
Name: "cloudflared"; Description: "{cm:TaskCloudflared}"; Flags: unchecked

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[UninstallDelete]
; Only generated Python bytecode in known installed application locations.
; Do not delete unknown files, portable data, user content or entire trees.
Type: files; Name: "{app}\app\__pycache__\*.pyc"
Type: files; Name: "{app}\app\__pycache__\*.pyo"
Type: dirifempty; Name: "{app}\app\__pycache__"
Type: files; Name: "{app}\app\cli\__pycache__\*.pyc"
Type: files; Name: "{app}\app\cli\__pycache__\*.pyo"
Type: dirifempty; Name: "{app}\app\cli\__pycache__"
Type: files; Name: "{app}\app\core\__pycache__\*.pyc"
Type: files; Name: "{app}\app\core\__pycache__\*.pyo"
Type: dirifempty; Name: "{app}\app\core\__pycache__"
Type: files; Name: "{app}\app\relay\__pycache__\*.pyc"
Type: files; Name: "{app}\app\relay\__pycache__\*.pyo"
Type: dirifempty; Name: "{app}\app\relay\__pycache__"
Type: files; Name: "{app}\app\screen\__pycache__\*.pyc"
Type: files; Name: "{app}\app\screen\__pycache__\*.pyo"
Type: dirifempty; Name: "{app}\app\screen\__pycache__"
Type: files; Name: "{app}\app\tools\__pycache__\*.pyc"
Type: files; Name: "{app}\app\tools\__pycache__\*.pyo"
Type: dirifempty; Name: "{app}\app\tools\__pycache__"
Type: files; Name: "{app}\app\transport\__pycache__\*.pyc"
Type: files; Name: "{app}\app\transport\__pycache__\*.pyo"
Type: dirifempty; Name: "{app}\app\transport\__pycache__"
Type: files; Name: "{app}\app\ui_server\__pycache__\*.pyc"
Type: files; Name: "{app}\app\ui_server\__pycache__\*.pyo"
Type: dirifempty; Name: "{app}\app\ui_server\__pycache__"
Type: files; Name: "{app}\python\__pycache__\*.pyc"
Type: files; Name: "{app}\python\__pycache__\*.pyo"
Type: dirifempty; Name: "{app}\python\__pycache__"
Type: dirifempty; Name: "{app}\app\transport"
Type: dirifempty; Name: "{app}\app\ui_server"
Type: dirifempty; Name: "{app}\app\screen"
Type: dirifempty; Name: "{app}\app\relay"
Type: dirifempty; Name: "{app}\app\tools"
Type: dirifempty; Name: "{app}\app\core"
Type: dirifempty; Name: "{app}\app\cli"
Type: dirifempty; Name: "{app}\python"
Type: dirifempty; Name: "{app}\app"
Type: dirifempty; Name: "{app}"

[Icons]
Name: "{group}\Ncodex"; Filename: "{app}\app\bin\ncodex-app.exe"; WorkingDir: "{app}"; IconFilename: "{app}\app\ncodex.ico"
Name: "{group}\Ncodex (Background)"; Filename: "{app}\python\pythonw.exe"; Parameters: "-B ""{app}\app\ncodex.py"" run --service"; WorkingDir: "{app}\app"; IconFilename: "{app}\app\ncodex.ico"
Name: "{autodesktop}\Ncodex"; Filename: "{app}\app\bin\ncodex-app.exe"; WorkingDir: "{app}"; IconFilename: "{app}\app\ncodex.ico"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "ncodex"; ValueData: """{app}\python\pythonw.exe"" -B ""{app}\app\ncodex.py"" run --service"; Flags: uninsdeletevalue; Tasks: autostart
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; ValueData: "{olddata};{app}\app\bin"; Check: NeedsAddPath(ExpandConstant('{app}\app\bin')); Tasks: addpath

[Run]
Filename: "winget"; Parameters: "install --id Cloudflare.cloudflared -e --silent --accept-package-agreements --accept-source-agreements"; StatusMsg: "Installing cloudflared..."; Flags: runhidden waituntilterminated skipifsilent; Tasks: cloudflared
Filename: "{app}\app\bin\ncodex-app.exe"; Description: "{cm:RunAfter}"; Flags: nowait postinstall skipifsilent

[Code]
function ActiveLangToConfigCode(): string;
var
  L: string;
begin
  L := ActiveLanguage();
  if L = 'ptBR' then Result := 'pt-BR'
  else if L = 'zhCN' then Result := 'zh-CN'
  else Result := L;
end;

function NeedsAddPath(Param: string): boolean;
var
  OrigPath: string;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', OrigPath) then
  begin
    Result := True;
    exit;
  end;
  Result := Pos(';' + UpperCase(Param) + ';', ';' + UpperCase(OrigPath) + ';') = 0;
end;

// Restart Manager (CloseApplications=yes) handles processes locking this
// installation. Do not kill all Ncodex processes by image name: another
// workspace/install may be active. Stop the target background daemon in its
// own UI before a controlled upgrade.
procedure CurStepChanged(CurStep: TSetupStep);
var
  CfgDir, CfgFile, LangCode, JsonText: string;
begin
  if CurStep = ssPostInstall then
  begin
    CfgDir := ExpandConstant('{userappdata}\ncodex');
    CfgFile := CfgDir + '\config.json';
    if not FileExists(CfgFile) then
    begin
      ForceDirectories(CfgDir);
      LangCode := ActiveLangToConfigCode();
      JsonText := '{' + #13#10 + '  "ui_lang": "' + LangCode + '"' + #13#10 + '}' + #13#10;
      SaveStringToFile(CfgFile, JsonText, False);
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  CfgDir, StateDir: string;
begin
  if (CurUninstallStep = usPostUninstall) and (not UninstallSilent()) then
  begin
    CfgDir := ExpandConstant('{userappdata}\ncodex');
    StateDir := ExpandConstant('{localappdata}\ncodex');
    if (DirExists(CfgDir) or DirExists(StateDir)) then
    begin
      if MsgBox(CustomMessage('RemoveData'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      begin
        DelTree(CfgDir, True, True, True);
        DelTree(StateDir, True, True, True);
      end;
    end;
  end;
end;
