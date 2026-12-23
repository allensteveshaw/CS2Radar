#pragma once
#include <wincrypt.h>
#include <dpapi.h>

namespace widget {
inline std::filesystem::path keyPath;
inline std::wstring savedKey(){
 std::ifstream f(keyPath,std::ios::binary|std::ios::ate);
 if(!f||f.tellg()<=0||f.tellg()>16384)return {};
 std::vector<BYTE> data(static_cast<size_t>(f.tellg()));
 f.seekg(0);
 if(!f.read(reinterpret_cast<char*>(data.data()),data.size()))return {};
 DATA_BLOB input{DWORD(data.size()),data.data()},plain{};
 if(!CryptUnprotectData(&input,nullptr,nullptr,nullptr,nullptr,CRYPTPROTECT_UI_FORBIDDEN,&plain))return {};
 std::wstring key(reinterpret_cast<wchar_t*>(plain.pbData),plain.cbData/sizeof(wchar_t));
 SecureZeroMemory(plain.pbData,plain.cbData);LocalFree(plain.pbData);
 if(key.find_first_of(L"\r\n")!=std::wstring::npos)return {};
 return key;
}
inline bool saveKey(wchar_t* value,size_t n){
 DATA_BLOB input{DWORD(n*sizeof(wchar_t)),reinterpret_cast<BYTE*>(value)},cipher{};
 if(!CryptProtectData(&input,L"CS2Radar Widget",nullptr,nullptr,nullptr,CRYPTPROTECT_UI_FORBIDDEN,&cipher))return false;
 auto temp=keyPath;temp+=L".tmp";
 std::ofstream f(temp,std::ios::binary);
 f.write(reinterpret_cast<char*>(cipher.pbData),cipher.cbData);f.close();
 LocalFree(cipher.pbData);
 return f&&MoveFileExW(temp.c_str(),keyPath.c_str(),MOVEFILE_REPLACE_EXISTING);
}
inline INT_PTR CALLBACK config(HWND window,UINT msg,WPARAM w,LPARAM){
 constexpr auto title=L"CS2Radar Widget";
 if(msg==WM_INITDIALOG){
  SendDlgItemMessageW(window,102,EM_SETLIMITTEXT,4096,0);
  return TRUE;
 }
 if(msg!=WM_COMMAND)return FALSE;
 switch(LOWORD(w)){
 case IDCANCEL:EndDialog(window,0);return TRUE;
 case 103:ShellExecuteW(window,L"open",L"https://doc.steamdt.com/",nullptr,nullptr,SW_SHOWNORMAL);return TRUE;
 case 104:
  if(MessageBoxW(window,L"移除本组件保存的 SteamDT 密钥？系统环境变量和主程序设置不受影响。",title,MB_YESNO|MB_ICONQUESTION)!=IDYES)return TRUE;
  if(!DeleteFileW(keyPath.c_str())&&GetLastError()!=ERROR_FILE_NOT_FOUND)
   MessageBoxW(window,L"移除失败，请检查文件权限。",title,MB_ICONERROR);
  else EndDialog(window,1);
  return TRUE;
 case IDOK:{
  wchar_t buffer[4097]={};
  GetDlgItemTextW(window,102,buffer,4097);
  wchar_t* p=buffer;
  while(*p==L' ')++p;
  if(!_wcsnicmp(p,L"Bearer ",7))p+=7;
  auto n=wcslen(p);
  while(n&&p[n-1]==L' ')--n;
  bool valid=n>=12&&wcsncmp(p,L"sk-",3);
  for(size_t i=0;i<n;i++)if(p[i]<33||p[i]>126||p[i]==L'*')valid=false;
  bool saved=valid&&saveKey(p,n);
  SecureZeroMemory(buffer,sizeof(buffer));
  if(saved)EndDialog(window,1);
  else MessageBoxW(window,valid?L"保存失败，请检查文件权限。":L"请粘贴完整的 SteamDT API Key。",title,MB_ICONWARNING);
  return TRUE;
 }
 }
 return FALSE;
}
}
