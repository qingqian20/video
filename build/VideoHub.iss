#define MyAppName "Video Hub"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "Video Hub"
#define Stage "D:\manage\video-hub\build\stage"

[Setup]
AppId={{A7E3D9B1-4C62-4F8A-B5D0-9E1C7A3F6D24}}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\{#MyAppName}
DefaultGroupName={#MyAppName}
OutputDir=D:\manage\video-hub\build\output
OutputBaseFilename=VideoHub_Setup_v1.0.0
Compression=zip
SolidCompression=no
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
WizardStyle=modern
UninstallDisplayIcon={sys}\shell32.dll,-16769

[Languages]
Name: "chinesesimplified"; MessagesFile: "D:\manage\video-hub\build\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "其他:"; Flags: unchecked

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Video Hub"; Filename: "{sys}\wscript.exe"; Parameters: """{app}\start.vbs"""; IconFilename: "{app}\python\python.exe"
Name: "{autodesktop}\Video Hub"; Filename: "{sys}\wscript.exe"; Parameters: """{app}\start.vbs"""; Tasks: desktopicon; IconFilename: "{app}\python\python.exe"

[Run]
Filename: "{sys}\wscript.exe"; Parameters: """{app}\start.vbs"""; Description: "立即启动 Video Hub"; Flags: nowait postinstall skipifsilent
