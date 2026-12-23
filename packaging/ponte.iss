; Instalador do Ponte (Inno Setup 6). Gerado automaticamente pelo GERAR_PONTE_EXE.bat.
; Instala: o programa, o runtime Visual C++ (se faltar), o componente da Apple
; (Apple Devices/iTunes) e o do Android (ADB), sempre da fonte oficial, regra de Firewall so para redes
; privadas e atalhos. Desinstala tudo o que criou (exceto o componente da Apple).

#ifndef AppVersion
  #define AppVersion "2.0.0"
#endif
#define AppName "Ponte"
#define AppExe "Ponte.exe"

[Setup]
AppId={{B1E8F3A2-5C7D-4E9A-9F21-3D6C0A7B8E41}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Matheus Medeiros Barros
AppPublisherURL=https://github.com/matheus1906-hash
AppSupportURL=https://github.com/matheus1906-hash
AppComments=Arquivos entre iPhone, iPad ou Android e o computador, por cabo ou Wi-Fi.
DefaultDirName={autopf}\Ponte
DefaultGroupName=Ponte
DisableProgramGroupPage=yes
OutputDir=..\dist\instalador
OutputBaseFilename=Ponte-Setup-{#AppVersion}
SetupIconFile=ponte.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
CloseApplications=force
RestartApplications=no
SetupLogging=yes
VersionInfoVersion={#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoCompany=Matheus Medeiros Barros
VersionInfoDescription=Instalador do Ponte

[Languages]
Name: "ptbr"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "Criar atalho na Área de Trabalho"; GroupDescription: "Atalhos:"
Name: "apple"; Description: "Instalar o componente da Apple para o iPhone (Apple Devices), se faltar"; GroupDescription: "Componentes:"
Name: "android"; Description: "Baixar do Google o componente para Android (ADB), nos termos do Android SDK"; GroupDescription: "Componentes:"
Name: "firewall"; Description: "Permitir o recebimento por Wi-Fi (QR code) somente em redes privadas"; GroupDescription: "Componentes:"

[InstallDelete]
; versões 1.2–1.4 eram instaladas por usuário, sem instalador
Type: filesandordirs; Name: "{localappdata}\Programs\Ponte"
Type: files; Name: "{userdesktop}\Ponte.lnk"
Type: files; Name: "{userdesktop}\Ponte.exe"
Type: files; Name: "{userprograms}\Ponte.lnk"

[Files]
Source: "..\dist\Ponte\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "setup_apple.ps1"; DestDir: "{app}\tools"; Flags: ignoreversion
Source: "setup_android.ps1"; DestDir: "{app}\tools"; Flags: ignoreversion
#ifexist "..\build\redist\vc_redist.x64.exe"
  #define HaveVC
Source: "..\build\redist\vc_redist.x64.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall; Check: NeedsVCRedist
#endif

[Icons]
Name: "{group}\Ponte"; Filename: "{app}\{#AppExe}"; Comment: "Arquivos entre iPhone, iPad ou Android e o PC"
Name: "{group}\Desinstalar o Ponte"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Ponte"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
#ifdef HaveVC
Filename: "{tmp}\vc_redist.x64.exe"; Parameters: "/install /quiet /norestart"; StatusMsg: "Instalando o Microsoft Visual C++ Runtime..."; Check: NeedsVCRedist; Flags: waituntilterminated
#endif
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Ponte (Wi-Fi)"""; Flags: runhidden waituntilterminated; Tasks: firewall
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""Ponte (Wi-Fi)"" dir=in action=allow program=""{app}\{#AppExe}"" enable=yes profile=private protocol=TCP"; StatusMsg: "Configurando o Firewall (somente redes privadas)..."; Flags: runhidden waituntilterminated; Tasks: firewall
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\tools\setup_apple.ps1"""; StatusMsg: "Verificando o componente da Apple (Apple Devices)... isso pode levar alguns minutos"; Flags: runasoriginaluser waituntilterminated; Tasks: apple
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\tools\setup_android.ps1"""; StatusMsg: "Baixando o componente do Android (Google)..."; Flags: runasoriginaluser waituntilterminated; Tasks: android
Filename: "{app}\{#AppExe}"; Description: "Abrir o Ponte agora"; Flags: nowait postinstall skipifsilent runasoriginaluser

[UninstallRun]
; Aberto, o Ponte prenderia os proprios arquivos e religaria o adb: tem de ser o primeiro.
Filename: "{sys}\taskkill.exe"; Parameters: "/f /im {#AppExe}"; Flags: runhidden; RunOnceId: "FecharPonte"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Ponte (Wi-Fi)"""; Flags: runhidden; RunOnceId: "RemoverFirewall"
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\tools\setup_android.ps1"" -Remove -Quiet"; Flags: runhidden; RunOnceId: "RemoverAdb"

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
function NeedsVCRedist: Boolean;
var
  Installed: Cardinal;
begin
  Result := not (RegQueryDWordValue(HKLM64, 'SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64', 'Installed', Installed) and (Installed = 1));
end;
