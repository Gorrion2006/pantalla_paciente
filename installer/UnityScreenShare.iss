#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#define AppName "Pantalla del paciente"

[Setup]
AppId={{B8B8B8E2-5A42-4C21-95B5-5D8D4C9A0F31}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Herramienta de transmisión local para Unity
DefaultDirName={autopf}\PantallaDelPaciente
DefaultGroupName={#AppName}
OutputDir=Output
OutputBaseFilename=PantallaPaciente-Setup-{#AppVersion}
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\PantallaPaciente.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes

[Languages]
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
Name: "desktopicon"; Description: "Crear un icono en el escritorio"; GroupDescription: "Accesos directos:"

[Files]
Source: "..\dist\PantallaPaciente\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\PantallaPaciente.exe"
Name: "{group}\{#AppName} (compartida en la red)"; Filename: "{app}\PantallaPaciente.exe"; Parameters: "--share"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\PantallaPaciente.exe"; Tasks: desktopicon

[Run]
; Firewall: solo redes PRIVADAS. El celular envía su señal a la consola; sin esta regla Windows pregunta la primera vez.
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""Pantalla del paciente"" dir=in action=allow program=""{app}\PantallaPaciente.exe"" enable=yes profile=private protocol=TCP"; Flags: runhidden; StatusMsg: "Configurando el Firewall (redes privadas)..."
; El video WebRTC lo recibe Edge, no la consola: también se permite su tráfico UDP en redes privadas.
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""Pantalla del paciente video"" dir=in action=allow program=""{commonpf32}\Microsoft\Edge\Application\msedge.exe"" enable=yes profile=private protocol=UDP"; Flags: runhidden; Check: EdgeExists
Filename: "{app}\PantallaPaciente.exe"; Description: "Abrir la consola ahora"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Pantalla del paciente"""; Flags: runhidden; RunOnceId: "FwTcp"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Pantalla del paciente video"""; Flags: runhidden; RunOnceId: "FwUdp"

[Code]
function EdgeExists: Boolean;
begin
  Result := FileExists(ExpandConstant('{commonpf32}\Microsoft\Edge\Application\msedge.exe'));
end;
