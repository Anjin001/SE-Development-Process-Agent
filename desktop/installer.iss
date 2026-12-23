#ifndef SourceCommit
  #error Build the desktop using desktop/build.py --installer
#endif
#ifndef Payload
  #error A frozen input list is required
#endif

[Setup]
AppName=SE-Agent
AppVersion={#SourceCommit}
AppVerName=SE-Agent · {#SourceCommit}
AppPublisherURL=https://github.com/Anjin001/SE-Development-Process-Agent
#ifdef IsolatedCheck
AppId=SE-Agent.Isolated.PackageCheck
CreateUninstallRegKey=no
UsePreviousAppDir=no
DefaultDirName={tmp}\SE-Agent-PackageCheck
#else
AppId={{8B661B60-F43B-403C-AE0D-EDDD818713D4}
DefaultDirName={localappdata}\Programs\SE-Agent
#endif
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\SE-Agent.exe
DisableProgramGroupPage=yes
DisableDirPage=yes
WizardStyle=modern
Compression=lzma2/fast
SolidCompression=yes
CloseApplications=no
RestartApplications=no
ChangesAssociations=no
SetupLogging=yes

[Languages]
Name: "zh"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Files]
#include Payload

#ifndef IsolatedCheck
[Tasks]
Name: "desktopicon"; Description: "在桌面创建工作台快捷方式"; Flags: unchecked

[Icons]
Name: "{userprograms}\SE-Agent"; Filename: "{app}\SE-Agent.exe"; WorkingDir: "{app}"
Name: "{userdesktop}\SE-Agent 工作台"; Filename: "{app}\SE-Agent.exe"; WorkingDir: "{app}"; Tasks: desktopicon
#endif

[Code]
function RuntimePresent(RootKey: Integer): Boolean;
var
  Version: String;
begin
  Result := RegQueryStringValue(RootKey,
    'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Version)
    and (Version <> '') and (Version <> '0.0.0.0');
end;

function InitializeSetup(): Boolean;
begin
  Result := RuntimePresent(HKLM32) or RuntimePresent(HKCU);
  if not Result then begin
    Log('WebView2 Runtime was not detected');
    SuppressibleMsgBox('此电脑缺少 Microsoft Edge WebView2 运行时，工作台暂时无法显示。' + #13#10 +
      '请从微软官网安装 Evergreen Runtime，再重新打开安装程序。' + #13#10 +
      'https://developer.microsoft.com/microsoft-edge/webview2/', mbError, MB_OK, IDOK);
  end;
end;
