//+------------------------------------------------------------------+
//| TraderIA guardian - file protocol (contracts of                  |
//| src/traderia/core/contracts/guardian.py): strict JSON, UTC       |
//| instants, SHA-256 and atomic files in the common folder.         |
//| ASCII source. No network, no DLL, no trading function here.      |
//+------------------------------------------------------------------+
#ifndef TRADERIA_PROTOCOL_MQH
#define TRADERIA_PROTOCOL_MQH

#define LEVEL_NONE 0
#define LEVEL_PAUSE 1
#define LEVEL_CLOSE 2
#define LEVEL_INVALID -1

#define PROTOCOL_STATUS 2          // guardian.json (ADR 0051)
#define PROTOCOL_BEAT 2            // heartbeat.json
#define PROTOCOL_CONFIG 2          // config.json
#define PROTOCOL_LOCK 1            // lock.json: same form, a lock set before the upgrade is still read after it
#define STALE_SECONDS_MAX 600      // largest heartbeat_stale_seconds the contract allows
#define MAX_FILE_BYTES 65536

enum JSON_KIND
  {
   JSON_STRING,
   JSON_NUMBER,
   JSON_LITERAL
  };

enum FILE_RESULT
  {
   FILE_IS_ABSENT,
   FILE_IS_READ,
   FILE_IS_UNREADABLE
  };

//--- names of KillSwitchLevel
string LevelName(const int level)
  {
   if(level==LEVEL_CLOSE)
      return "CLOSE_ALL_AND_LOCK";
   if(level==LEVEL_PAUSE)
      return "PAUSE_ENTRIES";
   return "NONE";
  }

int LevelFromName(const string name)
  {
   if(name=="CLOSE_ALL_AND_LOCK")
      return LEVEL_CLOSE;
   if(name=="PAUSE_ENTRIES")
      return LEVEL_PAUSE;
   if(name=="NONE")
      return LEVEL_NONE;
   return LEVEL_INVALID;
  }

bool IsDigits(const string text)
  {
   int length=StringLen(text);
   if(length==0 || length>18)
      return false;
   for(int i=0; i<length; i++)
     {
      ushort c=StringGetCharacter(text,i);
      if(c<'0' || c>'9')
         return false;
     }
   return true;
  }

//--- plain positive decimal: digits, optionally a point and digits; no sign, no exponent
bool IsPlainDecimal(const string text)
  {
   int point=StringFind(text,".");
   if(point<0)
      return IsDigits(text);
   return IsDigits(StringSubstr(text,0,point)) && IsDigits(StringSubstr(text,point+1));
  }

//+------------------------------------------------------------------+
//| Strict JSON reader. Every scalar is kept under its path          |
//| ("rules.heartbeat_stale_seconds", "managed_magics.0").           |
//| Duplicate keys, trailing text and unknown escapes are refused.   |
//+------------------------------------------------------------------+
class CJsonReader
  {
private:
   string            m_text;
   int               m_pos;
   int               m_length;
   string            m_paths[];
   string            m_values[];
   int               m_kinds[];

   ushort            Peek()
     {
      if(m_pos>=m_length)
         return 0;
      return StringGetCharacter(m_text,m_pos);
     }

   void              SkipSpaces()
     {
      while(m_pos<m_length)
        {
         ushort c=Peek();
         if(c!=' ' && c!='\t' && c!='\r' && c!='\n')
            return;
         m_pos++;
        }
     }

   bool              Take(const ushort expected)
     {
      SkipSpaces();
      if(m_pos>=m_length || Peek()!=expected)
         return false;
      m_pos++;
      return true;
     }

   bool              ReadHex(ushort &value)
     {
      if(m_pos+4>m_length)
         return false;
      int code=0;
      for(int i=0; i<4; i++)
        {
         ushort c=StringGetCharacter(m_text,m_pos+i);
         int digit=-1;
         if(c>='0' && c<='9')
            digit=c-'0';
         if(c>='a' && c<='f')
            digit=10+c-'a';
         if(c>='A' && c<='F')
            digit=10+c-'A';
         if(digit<0)
            return false;
         code=code*16+digit;
        }
      m_pos+=4;
      value=(ushort)code;
      return code!=0;
     }

   bool              ReadEscape(ushort &value)
     {
      ushort e=Peek();
      m_pos++;
      value=e;
      if(e=='"' || e=='\\' || e=='/')
         return true;
      if(e=='u')
         return ReadHex(value);
      if(e=='n')
         value=10;
      else if(e=='r')
         value=13;
      else if(e=='t')
         value=9;
      else if(e=='b')
         value=8;
      else if(e=='f')
         value=12;
      else
         return false;
      return true;
     }

   bool              ReadString(string &value)
     {
      value="";
      if(!Take('"'))
         return false;
      while(m_pos<m_length)
        {
         ushort c=Peek();
         m_pos++;
         if(c=='"')
            return true;
         if(c<32)
            return false;
         if(c=='\\' && !ReadEscape(c))
            return false;
         value+=ShortToString(c);
        }
      return false;
     }

   int               Find(const string path)
     {
      for(int i=0; i<ArraySize(m_paths); i++)
         if(m_paths[i]==path)
            return i;
      return -1;
     }

   bool              Store(const string path,const string value,const int kind)
     {
      int used=ArraySize(m_paths);
      if(used>=200 || Find(path)>=0)
         return false;
      ArrayResize(m_paths,used+1);
      ArrayResize(m_values,used+1);
      ArrayResize(m_kinds,used+1);
      m_paths[used]=path;
      m_values[used]=value;
      m_kinds[used]=kind;
      return true;
     }

   bool              ReadBare(const string path)
     {
      string word="";
      while(m_pos<m_length)
        {
         ushort c=Peek();
         if(c==',' || c=='}' || c==']' || c==' ' || c=='\r' || c=='\n' || c=='\t')
            break;
         word+=ShortToString(c);
         m_pos++;
        }
      if(word=="null" || word=="true" || word=="false")
         return Store(path,word,JSON_LITERAL);
      return IsPlainDecimal(word) && Store(path,word,JSON_NUMBER);
     }

   bool              ReadObject(const string path,const int depth)
     {
      if(!Take('{'))
         return false;
      if(Take('}'))
         return true;
      while(m_pos<m_length)
        {
         string key;
         if(!ReadString(key) || key=="" || StringFind(key,".")>=0 || !Take(':'))
            return false;
         string full=key;
         if(path!="")
            full=path+"."+key;
         if(!ReadValue(full,depth+1))
            return false;
         if(Take('}'))
            return true;
         if(!Take(','))
            return false;
        }
      return false;
     }

   bool              ReadArray(const string path,const int depth)
     {
      if(!Take('['))
         return false;
      if(Take(']'))
         return true;
      for(int i=0; m_pos<m_length; i++)
        {
         if(!ReadValue(path+"."+IntegerToString(i),depth+1))
            return false;
         if(Take(']'))
            return true;
         if(!Take(','))
            return false;
        }
      return false;
     }

   bool              ReadValue(const string path,const int depth)
     {
      if(depth>3)
         return false;
      SkipSpaces();
      ushort c=Peek();
      if(c=='"')
        {
         string value;
         return ReadString(value) && Store(path,value,JSON_STRING);
        }
      if(c=='{')
         return ReadObject(path,depth);
      if(c=='[')
         return ReadArray(path,depth);
      return ReadBare(path);
     }

public:
   bool              Parse(const string text)
     {
      m_text=text;
      m_pos=0;
      m_length=StringLen(text);
      ArrayResize(m_paths,0);
      ArrayResize(m_values,0);
      ArrayResize(m_kinds,0);
      SkipSpaces();
      if(Peek()!='{' || !ReadObject("",0))
         return false;
      SkipSpaces();
      return m_pos==m_length;
     }

   int               Count()
     {
      return ArraySize(m_paths);
     }

   bool              Text(const string path,string &value)
     {
      int i=Find(path);
      if(i<0 || m_kinds[i]!=JSON_STRING)
         return false;
      value=m_values[i];
      return true;
     }

   bool              Integer(const string path,long &value)
     {
      int i=Find(path);
      if(i<0 || m_kinds[i]!=JSON_NUMBER || !IsDigits(m_values[i]))
         return false;
      value=StringToInteger(m_values[i]);
      return true;
     }

   bool              IsNull(const string path)
     {
      int i=Find(path);
      return i>=0 && m_kinds[i]==JSON_LITERAL && m_values[i]=="null";
     }

   //--- decimals travel as strings ("120.5") in the contracts
   bool              Decimal(const string path,double &value)
     {
      int i=Find(path);
      if(i<0 || m_kinds[i]==JSON_LITERAL || !IsPlainDecimal(m_values[i]))
         return false;
      value=StringToDouble(m_values[i]);
      return true;
     }
  };

string HexDigit(const int value)
  {
   return StringSubstr("0123456789abcdef",value&15,1);
  }

//--- JSON string literal, ASCII only: every other UTF-16 unit is written as \uXXXX, read back identically
string JsonText(const string text)
  {
   string out="\"";
   for(int i=0; i<StringLen(text); i++)
     {
      ushort c=StringGetCharacter(text,i);
      if(c=='"' || c=='\\')
         out+="\\"+ShortToString(c);
      else if(c>=32 && c<127)
         out+=ShortToString(c);
      else
         out+="\\u"+HexDigit(c>>12)+HexDigit(c>>8)+HexDigit(c>>4)+HexDigit(c);
     }
   return out+"\"";
  }

//--- "2026-12-13T04:05:06Z", with or without a fraction, which is dropped (rounded down)
bool ParseUtc(const string text,datetime &value)
  {
   int length=StringLen(text);
   if(length<20 || StringGetCharacter(text,length-1)!='Z' || StringGetCharacter(text,10)!='T')
      return false;
   if(StringGetCharacter(text,4)!='-' || StringGetCharacter(text,7)!='-')
      return false;
   if(length>20 && (StringGetCharacter(text,19)!='.' || !IsDigits(StringSubstr(text,20,length-21))))
      return false;
   string plain=StringSubstr(text,0,4)+"."+StringSubstr(text,5,2)+"."+StringSubstr(text,8,2)+" "+StringSubstr(text,11,8);
   value=StringToTime(plain);
   return value>0 && TimeToString(value,TIME_DATE|TIME_SECONDS)==plain;
  }

string FormatUtc(const datetime value)
  {
   string text=TimeToString(value,TIME_DATE|TIME_SECONDS);
   StringReplace(text,".","-");
   StringReplace(text," ","T");
   return text+"Z";
  }

//--- reads a whole file of the common folder; the exact bytes are kept for the configuration fingerprint
FILE_RESULT ReadCommonFile(const string name,uchar &data[])
  {
   ArrayResize(data,0);
   if(!FileIsExist(name,FILE_COMMON))
      return FILE_IS_ABSENT;
   int handle=FileOpen(name,FILE_READ|FILE_BIN|FILE_COMMON|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(handle==INVALID_HANDLE)
     {
      if(FileIsExist(name,FILE_COMMON))
         return FILE_IS_UNREADABLE;
      return FILE_IS_ABSENT;
     }
   ulong size=FileSize(handle);
   bool complete=size>0 && size<=MAX_FILE_BYTES;
   if(complete)
      complete=FileReadArray(handle,data,0,(int)size)==(uint)size;
   FileClose(handle);
   if(complete)
      return FILE_IS_READ;
   return FILE_IS_UNREADABLE;
  }

//--- temporary file, then a rename that replaces: the connector never sees half a file (hypothesis H-GUARD-04)
bool WriteCommonFile(const string name,const string text)
  {
   uchar data[];
   int size=StringToCharArray(text,data,0,StringLen(text),CP_UTF8);
   if(size<=0)
      return false;
   string temporary=name+"."+IntegerToString(ChartID())+".guardian.tmp";
   int handle=FileOpen(temporary,FILE_WRITE|FILE_BIN|FILE_COMMON);
   if(handle==INVALID_HANDLE)
      return false;
   bool written=FileWriteArray(handle,data,0,size)==(uint)size;
   FileFlush(handle);
   FileClose(handle);
   if(written && FileMove(temporary,FILE_COMMON,name,FILE_COMMON|FILE_REWRITE))
      return true;
   FileDelete(temporary,FILE_COMMON);
   return false;
  }

string BytesToText(uchar &data[])
  {
   return CharArrayToString(data,0,ArraySize(data),CP_UTF8);
  }

string Sha256Hex(const uchar &data[])
  {
   uchar key[];
   uchar digest[];
   if(CryptEncode(CRYPT_HASH_SHA256,data,key,digest)!=32)
      return "";
   string out="";
   for(int i=0; i<32; i++)
      out+=HexDigit(digest[i]>>4)+HexDigit(digest[i]);
   return out;
  }

#endif
//+------------------------------------------------------------------+
