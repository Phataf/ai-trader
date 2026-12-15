//+------------------------------------------------------------------+
//| TraderIA guardian (lot 1, milestone 1.8 ; ADR 0011 and 0027).    |
//|                                                                  |
//| One per effective account identity (login and server), on any    |
//| chart of its terminal: a second one alerts and sends nothing.    |
//| It can close a position, delete a pending order or set a lock.   |
//| It never opens, never moves a stop and never lifts a lock by     |
//| itself. No network, no DLL, no secret. DEMO accounts only.       |
//|                                                                  |
//| Inputs:                                                          |
//|  GuardianMagic     magic number of its own closing deals, so the |
//|                    connector records them with origin GUARDIAN ; |
//|                    it must not be one of the managed magics.     |
//|  CloseDeviation    accepted deviation, in points, when the       |
//|                    symbol does not use market execution.         |
//| Every other rule comes from the signed mandate, through          |
//| traderia_<login>_config.json. Behaviour: mql5/README.md.         |
//+------------------------------------------------------------------+
#property copyright "TraderIA"

#include <TraderIA/Protocol.mqh>
#include <TraderIA/LockRule.mqh>
#include <TraderIA/LeaseRule.mqh>

#define EA_VERSION "0.2.0"
#define FUTURE_SKEW_SECONDS 5
#define MAX_EVENTS 20
#define EVENT_REPEAT_MS 60000
#define TRADES_PER_SECOND 0.15      // guardian share of the account: partition 9 + 9 (owner decision E4, D4 rates)
#define TRADES_PER_MINUTE 9         // the other 9 are the connector's; 0.15 x 60 = 9
#define TRADES_BURST 1
#define MAX_RETRY_MS 60000
#define CONFIG_FIXED_FIELDS 10     // six header fields and four rules; the rest are magics
#define LEASE_DRAW_ATTEMPTS 10
#define LEASE_NAME_PREFIX "tia_guardian_"
#define LEASE_NAME_HEX 24          // of the SHA-256 of login and server: the name shows neither

input long GuardianMagic=0;        // Magic of the guardian (required, not a managed magic)
input ulong CloseDeviation=100;    // Accepted deviation in points

struct Rules
  {
   long              stale_seconds;
   bool              close_on_stale;
   long              unprotected_seconds;
   bool              has_margin_rule;
   double            margin_level;
  };

struct TicketState
  {
   ulong             ticket;
   bool              seen;
   bool              unprotected;
   ulong             unprotected_since;
   ulong             next_try;
   int               failures;
  };

struct EventRecord
  {
   string            at;
   string            code;
   string            detail;
   ulong             tick;
  };

//--- MetaTrader keeps these values when the chart symbol or timeframe changes: see OnInit
long          g_login=0;           // 0: account not identified yet, nothing is done
bool          g_waiting_told=false;
string        g_prefix="";
CLockMemory   g_lock;
bool          g_lock_unreadable=false;
datetime      g_last_own_lock=0;
Rules         g_rules;
bool          g_configured=false;
string        g_config_sha="";
string        g_rejected_sha="";
long          g_magics[];
BeatRecord    g_beat;
ulong         g_beat_tick=0;
TicketState   g_tickets[];
EventRecord   g_events[];
double        g_tokens=0.0;         // empty after a start: no burst is given away
ulong         g_tokens_tick=0;
ulong         g_sent[];
string        g_read_key="";       // identity of the account just read: SHA-256 of login and server, never printed
string        g_account_key="";    // identity of the account it was started on
string        g_lease_name="";
long          g_lease_token=0;     // 0: none drawn yet; drawn once per instance
long          g_lease_word=0;      // last word it wrote
LEASE_STATE   g_lease_state=LEASE_WAITING;
bool          g_lease_refused=false;

//+------------------------------------------------------------------+
//| Events: published in the status, never with the account number   |
//+------------------------------------------------------------------+
void Report(const string code,const string detail="")
  {
   ulong now=GetTickCount64();
   int count=ArraySize(g_events);
   for(int i=count-1; i>=0; i--)
      if(g_events[i].code==code && g_events[i].detail==detail && now-g_events[i].tick<EVENT_REPEAT_MS)
         return;
   if(count>=MAX_EVENTS)
     {
      for(int i=1; i<count; i++)
         g_events[i-1]=g_events[i];
      count--;
     }
   ArrayResize(g_events,count+1);
   g_events[count].at=TimeToString(TimeTradeServer(),TIME_DATE|TIME_SECONDS);
   g_events[count].code=code;
   g_events[count].detail=detail;
   g_events[count].tick=now;
   Print("guardian ",code," ",detail);
  }

//+------------------------------------------------------------------+
//| Exclusivity (owner decision E4, P2): one guardian per account    |
//| identity. Its lease is a temporary terminal global variable,     |
//| named by a hash of login and server, changed only by compare-    |
//| and-set. Rule: LeaseRule.mqh. Hypothesis H-GUARD-07.             |
//+------------------------------------------------------------------+
string AccountKey(const long login,const string server)
  {
   uchar data[];
   StringToCharArray("traderia-guardian|"+IntegerToString(login)+"|"+server,data,0,WHOLE_ARRAY,CP_UTF8);
   return Sha256Hex(data);
  }

//--- false: nothing sure was read. found=-1: a value this rule never writes
bool ReadLeaseWord(const string name,long &found)
  {
   found=-1;
   double value=0.0;
   //--- created at zero, gone when the terminal stops; one created meanwhile by another guardian stays as it is
   if(!GlobalVariableCheck(name) && !GlobalVariableTemp(name) && !GlobalVariableCheck(name))
      return false;
   if(!GlobalVariableGet(name,value))
      return false;
   if(value>=0.0 && value<(double)LEASE_TOKEN_LIMIT*(double)LEASE_EXPIRY_SPAN && value==MathFloor(value))
      found=(long)value;
   return true;
  }

//--- once per instance, from a counter of the account identity: no two guardians of a terminal session share a token
bool DrawLeaseToken()
  {
   if(g_lease_token!=0)
      return true;
   string name=g_lease_name+"_n";
   for(int attempt=0; attempt<LEASE_DRAW_ATTEMPTS; attempt++)
     {
      long last=-1;
      if(!ReadLeaseWord(name,last) || last<0 || last+1>=LEASE_TOKEN_LIMIT)
         return false;
      if(GlobalVariableSetOnCondition(name,(double)(last+1),(double)last))
        {
         g_lease_token=last+1;
         return true;
        }
     }
   return false;
  }

//--- for good: no request, no file written, the lease variable never touched again
void LoseLease()
  {
   if(g_lease_state!=LEASE_LOST)
      Alert("TraderIA guardian: exclusivity lost, this guardian sends nothing more; remove it");
   g_lease_state=LEASE_LOST;
   Report("GUARDIAN_EXCLUSIVITY_LOST","ce gardien n'envoie plus rien");
  }

void RefuseLease()
  {
   if(!g_lease_refused)
      Alert("TraderIA guardian: another guardian holds this account, this one sends nothing");
   g_lease_refused=true;
   Report("GUARDIAN_NOT_EXCLUSIVE","un autre gardien tient ce compte, aucun envoi");
  }

//--- before each pass, each request and each file written: true only for the holder of the lease
bool ClaimLease()
  {
   if(g_lease_state==LEASE_LOST)
      return false;
   if(!DrawLeaseToken())
     {
      Report("LEASE_TOKEN_UNAVAILABLE");
      return false;
     }
   long now=(long)(GetTickCount64()/1000);
   long found=-1;
   if(!ReadLeaseWord(g_lease_name,found))
     {
      Report("LEASE_UNREADABLE");
      return false;                // nothing sure: nothing done this time, the state stays
     }
   LEASE_ACTION action=LeaseAction(g_lease_state,g_lease_token,g_lease_word,found,now);
   if(action==LEASE_LOSE || action==LEASE_STAY_LOST)
     {
      LoseLease();
      return false;
     }
   if(action==LEASE_REFUSE)
     {
      RefuseLease();
      return false;
     }
   long word=LeaseWord(g_lease_token,now+LEASE_SECONDS);
   if(GlobalVariableSetOnCondition(g_lease_name,(double)word,(double)found))
     {
      if(g_lease_state!=LEASE_OWNER)
         Report("LEASE_ACQUIRED");
      g_lease_state=LEASE_OWNER;
      g_lease_word=word;
      g_lease_refused=false;
      return true;
     }
   long again=-1;
   if(!ReadLeaseWord(g_lease_name,again) || again==found)
     {
      Report("LEASE_WRITE_FAILED");
      return false;
     }
   if(action==LEASE_RENEW)
      LoseLease();                 // replaced between the read and the write
   else
      RefuseLease();
   return false;
  }

//+------------------------------------------------------------------+
//| Files read: configuration, heartbeat, lock                       |
//+------------------------------------------------------------------+
void DefaultRules(Rules &rules)
  {
   rules.stale_seconds=60;
   rules.close_on_stale=false;
   rules.unprotected_seconds=5;
   rules.has_margin_rule=false;
   rules.margin_level=0.0;
  }

bool SameAccount(CJsonReader &json)
  {
   long protocol=0;
   long login=0;
   return json.Integer("protocol",protocol) && protocol==1 && json.Integer("login",login) && login==g_login;
  }

bool ParseConfig(const string text,Rules &rules,long &magics[])
  {
   CJsonReader json;
   string word;
   long number=0;
   datetime instant=0;
   if(!json.Parse(text) || !SameAccount(json))
      return false;
   if(!json.Text("mandate_id",word) || !json.Integer("mandate_version",number) || number<1)
      return false;
   if(!json.Text("mandate_envelope_sha256",word) || StringLen(word)!=64)
      return false;
   if(!json.Text("written_at_utc",word) || !ParseUtc(word,instant))
      return false;
   if(!json.Integer("rules.heartbeat_stale_seconds",rules.stale_seconds))
      return false;
   if(rules.stale_seconds<15 || rules.stale_seconds>600)
      return false;
   if(!json.Text("rules.on_heartbeat_stale",word) || (word!="ALERT_ONLY" && word!="CLOSE_ALL"))
      return false;
   rules.close_on_stale=word=="CLOSE_ALL";
   if(!json.Integer("rules.close_unprotected_after_seconds",rules.unprotected_seconds))
      return false;
   if(rules.unprotected_seconds<1 || rules.unprotected_seconds>60)
      return false;
   rules.margin_level=0.0;
   rules.has_margin_rule=!json.IsNull("rules.margin_level_emergency_pct");
   if(rules.has_margin_rule)
     {
      if(!json.Decimal("rules.margin_level_emergency_pct",rules.margin_level))
         return false;
      if(rules.margin_level<=0.0 || rules.margin_level>1000.0)
         return false;
     }
   int count=json.Count()-CONFIG_FIXED_FIELDS;
   if(count<1)
      return false;
   ArrayResize(magics,count);
   for(int i=0; i<count; i++)
      if(!json.Integer("managed_magics."+IntegerToString(i),magics[i]) || magics[i]==GuardianMagic)
         return false;
   return true;
  }

void ReadConfig()
  {
   uchar data[];
   FILE_RESULT result=ReadCommonFile(g_prefix+"config.json",data);
   if(result!=FILE_IS_READ)
     {
      //--- the last valid rules stay applied; the connector compares fingerprints and decides
      if(result==FILE_IS_ABSENT)
         Report("CONFIG_ABSENT");
      else
         Report("CONFIG_UNREADABLE");
      return;
     }
   string sha=Sha256Hex(data);
   if(sha=="" || sha==g_config_sha || sha==g_rejected_sha)
      return;
   Rules rules;
   long magics[];
   DefaultRules(rules);
   if(!ParseConfig(BytesToText(data),rules,magics))
     {
      g_rejected_sha=sha;
      Report("CONFIG_INVALID");
      return;
     }
   g_rules=rules;
   ArrayResize(g_magics,ArraySize(magics));
   for(int i=0; i<ArraySize(magics); i++)
      g_magics[i]=magics[i];
   g_config_sha=sha;
   g_rejected_sha="";
   g_configured=true;
   Report("CONFIG_APPLIED");
  }

bool ParseBeat(const string text,BeatRecord &beat)
  {
   CJsonReader json;
   string word;
   if(!json.Parse(text) || json.Count()!=6 || !SameAccount(json))
      return false;
   if(!json.Integer("seq",beat.seq) || !json.Text("written_at_utc",word) || !ParseUtc(word,beat.written))
      return false;
   if(!json.Text("connector_state",word))
      return false;
   if(word!="STARTING" && word!="CONNECTED" && word!="DEGRADED" && word!="PAUSED" && word!="STOPPING")
      return false;
   if(!json.Text("kill_level",word))
      return false;
   beat.level=LevelFromName(word);
   return beat.level!=LEVEL_INVALID;
  }

void ReadBeat(const datetime now,BeatRecord &current)
  {
   current.valid=false;
   current.seq=0;
   current.written=0;
   current.level=LEVEL_NONE;
   uchar data[];
   if(ReadCommonFile(g_prefix+"heartbeat.json",data)!=FILE_IS_READ || !ParseBeat(BytesToText(data),current))
      return;
   if(current.written>now+FUTURE_SKEW_SECONDS)
     {
      Report("HEARTBEAT_FROM_FUTURE");
      return;                      // doubtful clock: neither a sign of life nor a confirmation
     }
   current.valid=true;
   if(!g_beat.valid || current.seq!=g_beat.seq || current.written!=g_beat.written)
     {
      g_beat=current;
      g_beat_tick=GetTickCount64();
     }
  }

//--- the larger of the written age and the time since the file last changed: a clock set back hides nothing
long BeatAge(const datetime now)
  {
   long waited=(long)((GetTickCount64()-g_beat_tick)/1000);
   if(!g_beat.valid)
      return waited;               // never seen: counted from the start of the guardian
   long written=(long)(now-g_beat.written);
   if(written>waited)
      return written;
   return waited;
  }

bool ParseLock(const string text,LockRecord &lock)
  {
   CJsonReader json;
   string word;
   datetime instant=0;
   if(!json.Parse(text) || json.Count()!=6 || !SameAccount(json) || !json.Text("level",word))
      return false;
   lock.level=LevelFromName(word);
   if(lock.level!=LEVEL_PAUSE && lock.level!=LEVEL_CLOSE)
      return false;                // NONE does not exist in this file
   return json.Text("since_utc",lock.since) && ParseUtc(lock.since,instant)
          && json.Text("origin",lock.origin) && json.Text("reason",lock.reason);
  }

bool WriteLock(const LockRecord &lock)
  {
   if(!ClaimLease())
      return false;                // a guardian without the lease writes nothing: the memory holds the lock
   string text="{\"protocol\":";
   text+=PROTOCOL_VERSION;
   text+=",\"login\":"+IntegerToString(g_login);
   text+=",\"level\":"+JsonText(LevelName(lock.level));
   text+=",\"since_utc\":"+JsonText(lock.since);
   text+=",\"origin\":"+JsonText(lock.origin);
   text+=",\"reason\":"+JsonText(lock.reason)+"}";
   if(WriteCommonFile(g_prefix+"lock.json",text))
      return true;
   Report("LOCK_WRITE_FAILED");
   return false;
  }

void FollowLock(const BeatRecord &beat,const datetime now)
  {
   uchar data[];
   LockRecord found;
   ClearLock(found);
   FILE_RESULT result=ReadCommonFile(g_prefix+"lock.json",data);
   bool readable=result==FILE_IS_ABSENT || (result==FILE_IS_READ && ParseLock(BytesToText(data),found));
   g_lock_unreadable=!readable;
   if(!readable)
      Report("LOCK_UNREADABLE");
   LOCK_STEP step=g_lock.Step(readable,found,beat,now);
   if(step==LOCK_TAKEN)
      Report("LOCK_TAKEN",LevelName(g_lock.Level()));
   if(step==LOCK_DROPPED)
      Report("LOCK_RELEASED",LevelName(g_lock.Level()));
   if(step==LOCK_REWRITE)
     {
      LockRecord held;
      g_lock.Held(held);
      if(WriteLock(held))
        {
         g_lock.Rewritten();
         Report("LOCK_REWRITTEN",LevelName(held.level));
        }
     }
  }

//--- the guardian only ever sets the strongest level; a new event always has a new instant
void SetOwnLock(const string code,const string reason,const datetime now)
  {
   if(g_lock.Level()==LEVEL_CLOSE)
      return;
   datetime since=now;
   if(since<=g_last_own_lock)
      since=g_last_own_lock+1;
   g_last_own_lock=since;
   LockRecord lock;
   lock.level=LEVEL_CLOSE;
   lock.since=FormatUtc(since);
   lock.origin="GUARDIAN";
   lock.reason=reason;
   g_lock.Hold(lock,now);
   Report(code);
   WriteLock(lock);                // on failure the memory holds it and the next pass writes it again
  }

void CheckOwnReasons(const datetime now)
  {
   bool stale=BeatAge(now)>g_rules.stale_seconds;
   if(stale)
      Report("HEARTBEAT_STALE");
   if(!g_configured)
      return;                      // without signed rules, alerts only
   if(stale && g_rules.close_on_stale)
      SetOwnLock("LOCK_SET_STALE","battement de coeur perime",now);
   double level=AccountInfoDouble(ACCOUNT_MARGIN_LEVEL);
   if(g_rules.has_margin_rule && PositionsTotal()>0 && level>0.0 && level<g_rules.margin_level)
      SetOwnLock("LOCK_SET_MARGIN","niveau de marge sous le seuil d'urgence du mandat",now);
  }

//+------------------------------------------------------------------+
//| Closing. Requests respect the guardian share of the account      |
//| (ADR 0024 amended, E4): 0.15 per second, burst 1, 9 a minute.    |
//+------------------------------------------------------------------+
bool TakeTradeToken()
  {
   ulong now=GetTickCount64();
   g_tokens=MathMin((double)TRADES_BURST,g_tokens+(double)(now-g_tokens_tick)/1000.0*TRADES_PER_SECOND);
   g_tokens_tick=now;
   int kept=0;
   for(int i=0; i<ArraySize(g_sent); i++)
      if(now-g_sent[i]<60000)
        {
         g_sent[kept]=g_sent[i];
         kept++;
        }
   ArrayResize(g_sent,kept);
   if(g_tokens<1.0 || kept>=TRADES_PER_MINUTE)
      return false;
   g_tokens-=1.0;
   ArrayResize(g_sent,kept+1);
   g_sent[kept]=now;
   return true;
  }

int TicketIndex(const ulong ticket)
  {
   int count=ArraySize(g_tickets);
   for(int i=0; i<count; i++)
      if(g_tickets[i].ticket==ticket)
        {
         g_tickets[i].seen=true;
         return i;
        }
   ArrayResize(g_tickets,count+1);
   g_tickets[count].ticket=ticket;
   g_tickets[count].seen=true;
   g_tickets[count].unprotected=false;
   g_tickets[count].unprotected_since=0;
   g_tickets[count].next_try=0;
   g_tickets[count].failures=0;
   return count;
  }

void ForgetClosedTickets()
  {
   int kept=0;
   for(int i=0; i<ArraySize(g_tickets); i++)
      if(g_tickets[i].seen)
        {
         g_tickets[kept]=g_tickets[i];
         g_tickets[kept].seen=false;
         kept++;
        }
   ArrayResize(g_tickets,kept);
  }

bool TradingAllowed()
  {
   if(TerminalInfoInteger(TERMINAL_CONNECTED)==0)
     {
      Report("TERMINAL_DISCONNECTED");
      return false;
     }
   if(TerminalInfoInteger(TERMINAL_TRADE_ALLOWED)==0 || MQLInfoInteger(MQL_TRADE_ALLOWED)==0
      || AccountInfoInteger(ACCOUNT_TRADE_ALLOWED)==0 || AccountInfoInteger(ACCOUNT_TRADE_EXPERT)==0)
     {
      Report("TRADE_DISABLED","le gardien ne peut rien fermer");
      return false;
     }
   return true;
  }

//--- one request, then a growing pause for this ticket if it fails: a closed market is not hammered
void SendOnce(const MqlTradeRequest &request,const int index,const string done,const string failed)
  {
   ulong now=GetTickCount64();
   if(now<g_tickets[index].next_try || !ClaimLease() || !TakeTradeToken())
      return;
   MqlTradeResult result={};
   bool sent=OrderSend(request,result);
   if(sent && (result.retcode==TRADE_RETCODE_DONE || result.retcode==TRADE_RETCODE_DONE_PARTIAL
               || result.retcode==TRADE_RETCODE_PLACED))
     {
      g_tickets[index].failures=0;
      g_tickets[index].next_try=now+1000;
      Report(done,request.symbol);
      return;
     }
   g_tickets[index].failures++;
   ulong pause=1000;
   for(int i=1; i<g_tickets[index].failures && pause<MAX_RETRY_MS; i++)
      pause*=2;
   if(pause>MAX_RETRY_MS || result.retcode==TRADE_RETCODE_MARKET_CLOSED)
      pause=MAX_RETRY_MS;
   g_tickets[index].next_try=now+pause;
   Report(failed,request.symbol+" "+IntegerToString(result.retcode));
  }

ENUM_ORDER_TYPE_FILLING ClosingFill(const string symbol)
  {
   long modes=SymbolInfoInteger(symbol,SYMBOL_FILLING_MODE);
   if((modes&SYMBOL_FILLING_IOC)!=0)
      return ORDER_FILLING_IOC;    // a partial close is better than none
   if((modes&SYMBOL_FILLING_FOK)!=0)
      return ORDER_FILLING_FOK;
   return ORDER_FILLING_RETURN;
  }

//--- the position must be selected. Always the opposite side, on this ticket, never more than its volume
void CloseSelectedPosition(const ulong ticket,const int index,const string done,const string failed)
  {
   string symbol=PositionGetString(POSITION_SYMBOL);
   long type=-1;
   double volume=0.0;
   if(!PositionGetInteger(POSITION_TYPE,type) || !PositionGetDouble(POSITION_VOLUME,volume) || volume<=0.0)
      return;                      // zero would mean "bought": the next pass reads it again
   if(type!=POSITION_TYPE_BUY && type!=POSITION_TYPE_SELL)
      return;
   bool bought=type==POSITION_TYPE_BUY;
   double largest=SymbolInfoDouble(symbol,SYMBOL_VOLUME_MAX);
   MqlTradeRequest request={};
   request.action=TRADE_ACTION_DEAL;
   request.position=ticket;
   request.symbol=symbol;
   request.volume=volume;
   if(largest>0.0 && volume>largest)
      request.volume=largest;      // the rest goes with the next pass
   if(bought)
     {
      request.type=ORDER_TYPE_SELL;
      request.price=SymbolInfoDouble(symbol,SYMBOL_BID);
     }
   else
     {
      request.type=ORDER_TYPE_BUY;
      request.price=SymbolInfoDouble(symbol,SYMBOL_ASK);
     }
   if(request.price<=0.0)
      request.price=PositionGetDouble(POSITION_PRICE_CURRENT);
   request.deviation=CloseDeviation;
   request.type_filling=ClosingFill(symbol);
   request.magic=(ulong)GuardianMagic;
   request.comment="tia-guardian";
   SendOnce(request,index,done,failed);
  }

void DeletePendingOrders()
  {
   for(int i=OrdersTotal()-1; i>=0; i--)
     {
      ulong ticket=OrderGetTicket(i);
      if(ticket==0)
         continue;
      MqlTradeRequest request={};
      request.action=TRADE_ACTION_REMOVE;
      request.order=ticket;
      request.symbol=OrderGetString(ORDER_SYMBOL);
      SendOnce(request,TicketIndex(ticket),"ORDER_DELETED","DELETE_FAILED");
     }
  }

bool IsManaged(const long magic)
  {
   for(int i=0; i<ArraySize(g_magics); i++)
      if(g_magics[i]==magic)
         return true;
   return false;
  }

//--- counts the positions without a stop and remembers since when each one has none
int WatchStops()
  {
   int without_stop=0;
   ulong now=GetTickCount64();
   for(int i=PositionsTotal()-1; i>=0; i--)
     {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0)
         continue;
      int index=TicketIndex(ticket);
      double stop=0.0;
      if(!PositionGetDouble(POSITION_SL,stop))
        {
         without_stop++;           // told, but a failed read never closes: the delay starts again
         g_tickets[index].unprotected=false;
         continue;
        }
      if(stop>0.0)
        {
         g_tickets[index].unprotected=false;
         continue;
        }
      without_stop++;
      if(!g_tickets[index].unprotected)
        {
         g_tickets[index].unprotected=true;
         g_tickets[index].unprotected_since=now;
        }
      Report("POSITION_WITHOUT_STOP",PositionGetString(POSITION_SYMBOL));
     }
   return without_stop;
  }

//--- under the strongest lock everything is closed; otherwise only managed positions left without a stop
void Protect(const int without_stop)
  {
   bool close_all=g_lock.Level()==LEVEL_CLOSE;
   bool needed=close_all && PositionsTotal()+OrdersTotal()>0;
   if(!close_all)
      needed=g_configured && without_stop>0;
   if(!needed || !TradingAllowed())
      return;
   ulong now=GetTickCount64();
   for(int i=PositionsTotal()-1; i>=0; i--)
     {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0)
         continue;
      int index=TicketIndex(ticket);
      if(close_all)
        {
         CloseSelectedPosition(ticket,index,"POSITION_CLOSED","CLOSE_FAILED");
         continue;
        }
      if(!g_tickets[index].unprotected || !IsManaged(PositionGetInteger(POSITION_MAGIC)))
         continue;
      if(now-g_tickets[index].unprotected_since>=(ulong)(g_rules.unprotected_seconds*1000))
         CloseSelectedPosition(ticket,index,"UNPROTECTED_CLOSED","UNPROTECTED_CLOSE_FAILED");
     }
   if(close_all)
      DeletePendingOrders();
  }

//+------------------------------------------------------------------+
//| Status, every second (contract GuardianStatus)                   |
//+------------------------------------------------------------------+
void WriteStatus(const int without_stop,const datetime now)
  {
   if(!ClaimLease())
      return;
   int level=g_lock.Level();
   if(g_lock_unreadable && level<LEVEL_PAUSE)
      level=LEVEL_PAUSE;           // something is written there: no entry until it is understood
   long age=BeatAge(now);
   if(age<0)
      age=0;
   string margin="null";
   if(AccountInfoDouble(ACCOUNT_MARGIN)>0.0)
      margin="\""+DoubleToString(AccountInfoDouble(ACCOUNT_MARGIN_LEVEL),2)+"\"";
   string config="null";
   if(g_configured)
      config=JsonText(g_config_sha);
   string text="{\"protocol\":";
   text+=PROTOCOL_VERSION;
   text+=",\"login\":"+IntegerToString(g_login);
   text+=",\"written_at_server\":"+JsonText(TimeToString(TimeTradeServer(),TIME_DATE|TIME_SECONDS));
   text+=",\"ea_version\":"+JsonText(EA_VERSION);
   text+=",\"balance\":\""+DoubleToString(AccountInfoDouble(ACCOUNT_BALANCE),2)+"\"";
   text+=",\"equity\":\""+DoubleToString(AccountInfoDouble(ACCOUNT_EQUITY),2)+"\"";
   text+=",\"margin_level_pct\":"+margin;
   text+=",\"lock_state\":"+JsonText(LevelName(level));
   text+=",\"heartbeat_age_seconds\":"+IntegerToString(age);
   text+=",\"positions_open\":"+IntegerToString(PositionsTotal());
   text+=",\"positions_without_stop\":"+IntegerToString(without_stop);
   text+=",\"config_sha256\":"+config;
   text+=",\"events\":[";
   for(int i=0; i<ArraySize(g_events); i++)
     {
      if(i>0)
         text+=",";
      text+="{\"at_server\":"+JsonText(g_events[i].at);
      text+=",\"code\":"+JsonText(g_events[i].code);
      text+=",\"detail\":"+JsonText(g_events[i].detail)+"}";
     }
   text+="]}";
   if(!WriteCommonFile(g_prefix+"guardian.json",text))
      Print("guardian STATUS_WRITE_FAILED");
  }

//+------------------------------------------------------------------+
enum ACCOUNT_CHECK
  {
   ACCOUNT_IS_UNKNOWN,             // not read: wait, do nothing, send nothing
   ACCOUNT_IS_ACCEPTED,
   ACCOUNT_IS_REFUSED
  };

bool ReadAccount(const ENUM_ACCOUNT_INFO_INTEGER property,long &value)
  {
   ResetLastError();
   value=AccountInfoInteger(property);
   return GetLastError()==0;
  }

//--- DEMO is the raw value 0, and so is a failed read, which may set no error. The mode counts only when the account is
//--- loaded at that very moment: the same login before and after it, and a named server (hypothesis H-GUARD-06)
ACCOUNT_CHECK CheckAccount(long &login)
  {
   login=0;
   long number=0;
   long mode=-1;
   long again=0;
   if(!ReadAccount(ACCOUNT_LOGIN,number) || number<=0)
      return ACCOUNT_IS_UNKNOWN;
   bool read=ReadAccount(ACCOUNT_TRADE_MODE,mode);
   if(!ReadAccount(ACCOUNT_LOGIN,again) || again!=number || !read)
      return ACCOUNT_IS_UNKNOWN;
   ResetLastError();
   string server=AccountInfoString(ACCOUNT_SERVER);
   if(GetLastError()!=0 || server=="")
      return ACCOUNT_IS_UNKNOWN;
   login=number;
   g_read_key=AccountKey(number,server);
   if(g_read_key=="")
      return ACCOUNT_IS_UNKNOWN;
   if(g_login!=0 && login!=g_login)
      return ACCOUNT_IS_REFUSED;   // the lock in memory belongs to the first account
   if(g_login!=0 && g_read_key!=g_account_key)
      return ACCOUNT_IS_REFUSED;   // same number on another server: another account, and its lease is not this one
   if(g_login==0 && TerminalInfoInteger(TERMINAL_CONNECTED)==0)
      return ACCOUNT_IS_UNKNOWN;
   if(mode!=ACCOUNT_TRADE_MODE_DEMO)
      return ACCOUNT_IS_REFUSED;   // the real mode stays locked (ADR 0006)
   return ACCOUNT_IS_ACCEPTED;
  }

void Start(const long login)
  {
   g_login=login;
   g_account_key=g_read_key;
   g_lease_name=LEASE_NAME_PREFIX+StringSubstr(g_account_key,0,LEASE_NAME_HEX);
   g_prefix="traderia_"+IntegerToString(g_login)+"_";
   g_beat.valid=false;
   g_beat.seq=0;
   g_beat.written=0;
   g_beat.level=LEVEL_NONE;
   g_beat_tick=GetTickCount64();
   g_tokens_tick=g_beat_tick;
   Report("GUARDIAN_STARTED",EA_VERSION);
  }

//--- also called after a change of symbol, timeframe or inputs, with every global kept. The rules are read again,
//--- so that the published fingerprint is always the one of the rules applied. The lock, the last heartbeat and the
//--- request quota stay: a chart change must not make the guardian forget them.
int OnInit()
  {
   if(GuardianMagic<=0)
     {
      Print("guardian refused: GuardianMagic is required");
      return INIT_PARAMETERS_INCORRECT;
     }
   DefaultRules(g_rules);
   g_configured=false;
   g_config_sha="";
   g_rejected_sha="";
   ArrayResize(g_magics,0);
   g_waiting_told=false;
   long login=0;
   if(CheckAccount(login)==ACCOUNT_IS_REFUSED)
     {
      Print("guardian refused: not a demo account, or not the account it was started on");
      return INIT_FAILED;
     }
   if(!EventSetTimer(1))
      return INIT_FAILED;
   return INIT_SUCCEEDED;          // an account not read yet is waited for: INIT_FAILED would unload the guardian
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   if(reason==REASON_CHARTCHANGE || reason==REASON_PARAMETERS)
      return;                      // the same instance goes on with every global: the lease stays its own
   if(g_lease_state==LEASE_OWNER)
      GlobalVariableSetOnCondition(g_lease_name,0.0,(double)g_lease_word);
   if(g_lease_state!=LEASE_LOST)
     {
      g_lease_state=LEASE_WAITING; // freed above only if still its own; a lost lease is never touched
      g_lease_word=0;
     }
  }

void OnTimer()
  {
   long login=0;
   ACCOUNT_CHECK account=CheckAccount(login);
   if(account==ACCOUNT_IS_REFUSED)
     {
      if(g_login!=0)
         LoseLease();              // another account identity under it: this lease is not its own any more
      Print("guardian stopped: not a demo account, or not the account it was started on");
      EventKillTimer();
      ExpertRemove();
      return;
     }
   if(account==ACCOUNT_IS_UNKNOWN)
     {
      if(!g_waiting_told)
         Print("guardian waiting: the account is not known yet");
      g_waiting_told=true;
      return;
     }
   g_waiting_told=false;
   if(g_login==0)
      Start(login);
   if(!ClaimLease())
      return;                      // not the holder: alerts only, nothing read, written or sent
   datetime now=TimeGMT();
   BeatRecord beat;
   ReadConfig();
   ReadBeat(now,beat);
   FollowLock(beat,now);
   CheckOwnReasons(now);
   int without_stop=WatchStops();
   Protect(without_stop);
   ForgetClosedTickets();
   WriteStatus(without_stop,now);
  }
//+------------------------------------------------------------------+
