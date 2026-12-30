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
//|                                                                  |
//| Quota (variant S, T4): every request is written in the journal   |
//| tia_quota_<fingerprint>.json before it is sent; at each lease    |
//| acquisition the journal is resumed, or a minute is blocked.      |
//|                                                                  |
//| Protocol 2 (ADR 0051): the status says whether it can close and  |
//| with which magic; a lock is acknowledged only by its own name;   |
//| a configuration signed for another version is refused.           |
//|                                                                  |
//| Silent program (on_heartbeat_stale CLOSE_ALL): only the time the |
//| guardian runs is counted, held while the market is surely closed;|
//| nothing is locked when there is nothing to close (LockRule.mqh). |
//|                                                                  |
//| Outside the hedging mode it sends nothing and writes no status:  |
//| only the stop kept by the broker protects.                       |
//+------------------------------------------------------------------+
#property copyright "TraderIA"

#include <TraderIA/Protocol.mqh>
#include <TraderIA/LockRule.mqh>
#include <TraderIA/LeaseRule.mqh>
#include <TraderIA/QuotaRule.mqh>

#define EA_VERSION "0.4.0"
//--- SHA-256 of the five sources of this program, this value blanked: scripts/guardian_artifact.py mark
#define SOURCE_MARK "9acfe9f9a0342d5219ef2ac2ce2c7084aa0bfc570ef0cbdd277525179748495c"
#define FUTURE_SKEW_SECONDS 5
#define MAX_EVENTS 20
#define EVENT_REPEAT_MS 60000
#define TRADES_PER_SECOND 0.15      // guardian share of the account: partition 9 + 9 (owner decision E4, D4 rates)
#define TRADES_PER_MINUTE 9         // the other 9 are the connector's; 0.15 x 60 = 9
#define TRADES_BURST 1              // the same values as QUOTA_* in QuotaRule.mqh, which counts them (tested)
#define MAX_RETRY_MS 60000
#define CONFIG_FIXED_FIELDS 11     // six header fields and five rules; the rest are magics
#define LEASE_DRAW_ATTEMPTS 10
#define LEASE_NAME_PREFIX "tia_guardian_"
#define LEASE_NAME_HEX 24          // of the SHA-256 of login and server: the name shows neither
#define QUOTA_NAME_PREFIX "tia_quota_"
#define QUOTA_MAX_STARTS 32        // starts kept in the journal: more than enough for GUARDIAN_RESTART_LOOP
#define SESSIONS_PER_DAY_MAX 32    // sessions read for one day of the week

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

//--- the five permissions a closing request needs, under their names in the status
struct TradeFlags
  {
   bool              terminal_connected;
   bool              terminal_trade_allowed;
   bool              mql_trade_allowed;
   bool              account_trade_allowed;
   bool              account_trade_expert;
  };

struct TicketState
  {
   ulong             ticket;
   bool              seen;
   bool              sent;            // a close or a delete was sent: confirmed only once its selection fails
   bool              unprotected;
   long              unprotected_since;
   long              next_try;
   int               failures;
  };

struct EventRecord
  {
   string            at;
   string            code;
   string            detail;
   long              tick;
  };

//--- the account mode, as one pass reads it. A failed read is not an answer: it refuses the same, under another word
enum HEDGING_READ
  {
   HEDGING_NOT_ASKED,              // before the first pass
   HEDGING_UNREAD,
   HEDGING_ON,
   HEDGING_OFF
  };

//--- last price time seen for a symbol there is something to close on
struct PriceSeen
  {
   string            symbol;
   long              time_msc;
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
long          g_beat_tick=0;
BeatRecord    g_last_read;         // last heartbeat read, even one from the future: only tells whether a new one came
bool          g_beat_alive=false;  // this pass read a new heartbeat of a program able to act
SilenceRecord g_silence;
PriceSeen     g_prices[];
TicketState   g_tickets[];         // positions
TicketState   g_orders[];          // pending orders, apart: an order and a position may share a ticket number
bool          g_positions_read=true; // false: a position read failed this pass, nothing is forgotten nor confirmed
bool          g_orders_read=true;
EventRecord   g_events[];
double        g_tokens=0.0;         // empty after a start: no burst is given away
long          g_tokens_tick=0;
long          g_sent[];            // the request window: monotonic instants of the last minute
string        g_quota_name;        // tia_quota_<24 hex of the fingerprint>.json: neither login nor server
string        g_quota_mark;
bool          g_quota_started=false; // a decision was taken at a lease acquisition
bool          g_quota_failed=false;  // the last journal write failed: no request until a write succeeds
double        g_trial_tokens=0.0;   // a request taken on trial copies, kept only once the journal holds it
long          g_trial_tokens_tick=0;
long          g_trial_sent[];
long          g_start_utc_s[];     // starts of the last ten minutes, for GUARDIAN_RESTART_LOOP
long          g_start_tick_ms[];
long          g_clock_tick_ms=0;   // both clocks at the last pass, for a step of the wall clock while running
long          g_clock_utc_s=0;
string        g_read_key="";       // identity of the account just read: SHA-256 of login and server, never printed
string        g_account_key="";    // identity of the account it was started on
string        g_lease_name="";
long          g_lease_token=0;     // 0: none drawn yet; drawn once per instance
long          g_lease_word=0;      // last word it wrote
LEASE_STATE   g_lease_state=LEASE_WAITING;
bool          g_lease_refused=false;
TradeFlags    g_trade_flags;       // read once per pass, before any decision to close
bool          g_can_close=false;
bool          g_trade_known=false; // false: never read yet, the first reading is published too
HEDGING_READ  g_hedging=HEDGING_NOT_ASKED; // this pass: without HEDGING_ON nothing is sent, no status is written

//+------------------------------------------------------------------+
//| The one monotonic clock (T4, E4), in milliseconds: the time since |
//| the computer started; under the tester, the simulated time       |
//| (hypothesis H-TESTER-NOWMS).                                     |
//+------------------------------------------------------------------+
long NowMs()
  {
   if(MQLInfoInteger(MQL_TESTER)!=0)
     {
      MqlTick tick;
      if(SymbolInfoTick(_Symbol,tick))
         return tick.time_msc;
      return (long)TimeCurrent()*1000;
     }
   return (long)GetTickCount64();
  }

//+------------------------------------------------------------------+
//| Events: published in the status, never with the account number.  |
//| The same event is published once a minute, unless always is set. |
//+------------------------------------------------------------------+
void Report(const string code,const string detail="",const bool always=false)
  {
   long now=NowMs();
   int count=ArraySize(g_events);
   for(int i=count-1; i>=0 && !always; i--)
      if(g_events[i].code==code && g_events[i].detail==detail && now-g_events[i].tick<EVENT_REPEAT_MS)
         return;
   if(count>=MAX_EVENTS)
     {
      //--- the start event carries the source mark: it stays, the oldest of the others leaves
      int first=g_events[0].code=="GUARDIAN_STARTED" ? 1 : 0;
      for(int i=first+1; i<count; i++)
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
//| Quota journal (variant S, T4, E1 and E2). Rule: QuotaRule.mqh.   |
//| Written by the lease holder only: before each request, at each   |
//| pass and at each decision. No login, no server, in the name as   |
//| in the content. Hypothesis H-GUARD-QUOTA-FILE.                   |
//+------------------------------------------------------------------+
string QuotaLongs(const long &values[])
  {
   string text="[";
   for(int i=0; i<ArraySize(values); i++)
      text+=(i==0 ? "" : ",")+IntegerToString(values[i]);
   return text+"]";
  }

//--- a field of the journal: an array of whole numbers, present even when empty
bool QuotaReadLongs(CJsonReader &json,const string text,const string name,long &values[])
  {
   ArrayResize(values,0);
   if(StringFind(text,"\""+name+"\":[")<0)
      return false;
   for(int i=0; i<QUOTA_MAX_STARTS*2; i++)
     {
      long value=0;
      if(!json.Integer(name+"."+IntegerToString(i),value))
         return true;              // the end, or a value this rule never writes: the count below tells them apart
      ArrayResize(values,i+1);
      values[i]=value;
     }
   return true;
  }

//--- starts of the last ten minutes only, the most recent QUOTA_MAX_STARTS at most
void QuotaKeepStarts(const long now_utc)
  {
   int count=ArraySize(g_start_utc_s);
   int kept=0;
   for(int i=0; i<count; i++)
      if(now_utc-g_start_utc_s[i]<RESTARTS_WINDOW_S && count-i<=QUOTA_MAX_STARTS)
        {
         g_start_utc_s[kept]=g_start_utc_s[i];
         g_start_tick_ms[kept]=g_start_tick_ms[i];
         kept++;
        }
   ArrayResize(g_start_utc_s,kept);
   ArrayResize(g_start_tick_ms,kept);
  }

//--- the window on trial is written; each intent also with its wall time, for the reader of the file
string QuotaJournalText(const long now_tick,const long now_utc)
  {
   long intent_utc[];
   ArrayResize(intent_utc,ArraySize(g_trial_sent));
   for(int i=0; i<ArraySize(g_trial_sent); i++)
     {
      long age=now_tick-g_trial_sent[i];
      long seconds=age>=0 ? age/1000 : -((999-age)/1000);
      intent_utc[i]=now_utc-seconds;
     }
   string text="{\"ea_version\":"+JsonText(EA_VERSION);
   text+=",\"empreinte\":"+JsonText(g_quota_mark);
   text+=",\"alive_tick_ms\":"+IntegerToString(now_tick);
   text+=",\"alive_utc_s\":"+IntegerToString(now_utc);
   text+=",\"intent_tick_ms\":"+QuotaLongs(g_trial_sent);
   text+=",\"intent_utc_s\":"+QuotaLongs(intent_utc);
   text+=",\"start_utc_s\":"+QuotaLongs(g_start_utc_s);
   text+=",\"start_tick_ms\":"+QuotaLongs(g_start_tick_ms)+"}";
   return text;
  }

//--- taken: a request on trial copies (TakeTradeToken), kept only if the journal holds it; otherwise the window held
//--- is written as it stands. A failed write forbids every request until a write succeeds
bool QuotaJournalWrite(const bool taken)
  {
   long now_tick=NowMs();
   long now_utc=(long)TimeGMT();
   if(!taken)
     {
      g_trial_tokens=g_tokens;
      g_trial_tokens_tick=g_tokens_tick;
      ArrayResize(g_trial_sent,ArraySize(g_sent));
      ArrayCopy(g_trial_sent,g_sent);
     }
   QuotaKeepStarts(now_utc);
   if(!WriteCommonFile(g_quota_name,QuotaJournalText(now_tick,now_utc)))
     {
      g_quota_failed=true;
      Report("QUOTA_JOURNAL_WRITE_FAILED");
      return false;
     }
   g_quota_failed=false;
   g_tokens=g_trial_tokens;
   g_tokens_tick=g_trial_tokens_tick;
   ArrayResize(g_sent,ArraySize(g_trial_sent));
   ArrayCopy(g_sent,g_trial_sent);
   return true;
  }

//--- the decision of a lease acquisition: the journal resumed, its intents two seconds younger, or a blackout of a
//--- minute with nine fictitious requests, closes included. The bucket starts empty either way
void QuotaDecide()
  {
   long now_tick=NowMs();
   long now_utc=(long)TimeGMT();
   uchar data[];
   FILE_RESULT result=ReadCommonFile(g_quota_name,data);
   string text="";
   if(result==FILE_IS_READ)
      text=BytesToText(data);
   CJsonReader json;
   string version="";
   string mark="";
   long alive_tick=0;
   long alive_utc=0;
   long intent_tick[];
   long intent_utc[];
   long start_utc[];
   long start_tick[];
   bool readable=result==FILE_IS_READ && json.Parse(text) && json.Text("ea_version",version)
                 && json.Text("empreinte",mark) && json.Integer("alive_tick_ms",alive_tick)
                 && json.Integer("alive_utc_s",alive_utc) && QuotaReadLongs(json,text,"intent_tick_ms",intent_tick)
                 && QuotaReadLongs(json,text,"intent_utc_s",intent_utc)
                 && QuotaReadLongs(json,text,"start_utc_s",start_utc)
                 && QuotaReadLongs(json,text,"start_tick_ms",start_tick);
   int fields=4+ArraySize(intent_tick)+ArraySize(intent_utc)+ArraySize(start_utc)+ArraySize(start_tick);
   if(readable && json.Count()!=fields)
      readable=false;              // a field, or a value, this rule never writes
   long window[];
   string reason="";
   QUOTA_START start=QuotaStart(result!=FILE_IS_ABSENT,readable,mark==g_quota_mark,version==EA_VERSION,alive_tick,
                                alive_utc,now_tick,now_utc,intent_tick,intent_utc,start_utc,start_tick,window,reason);
   g_tokens=0.0;
   g_tokens_tick=now_tick;
   ArrayResize(g_sent,ArraySize(window));
   for(int i=0; i<ArraySize(window); i++)
      g_sent[i]=window[i];
   if(reason=="" || reason=="HOST_RESTART" || reason=="CLOCK_STEP")
     {
      //--- a journal of this account and rule: its starts count
      ArrayResize(g_start_utc_s,ArraySize(start_utc));
      ArrayResize(g_start_tick_ms,ArraySize(start_tick));
      for(int i=0; i<ArraySize(start_utc); i++)
        {
         g_start_utc_s[i]=start_utc[i];
         g_start_tick_ms[i]=start_tick[i];
        }
     }
   int count=ArraySize(g_start_utc_s);
   ArrayResize(g_start_utc_s,count+1);
   ArrayResize(g_start_tick_ms,count+1);
   g_start_utc_s[count]=now_utc;
   g_start_tick_ms[count]=now_tick;
   QuotaKeepStarts(now_utc);
   g_clock_tick_ms=now_tick;
   g_clock_utc_s=now_utc;
   g_quota_started=true;
   if(start==QUOTA_START_RESUMED)
      Report("QUOTA_RESUMED",IntegerToString(ArraySize(window)));
   else
      Report("QUOTA_STATE_UNKNOWN",reason);
   if(ArraySize(g_start_utc_s)>RESTARTS_ALERT)
      Report("GUARDIAN_RESTART_LOOP",IntegerToString(ArraySize(g_start_utc_s)));
   QuotaJournalWrite(false);
  }

//--- the beat of the holder, every pass after the claim. A step of the wall clock while running is told (D3); the
//--- quota stays counted on the monotonic clock, with no reset and no blackout
void QuotaJournalAlive()
  {
   if(!g_quota_started)
      return;
   long now_tick=NowMs();
   long now_utc=(long)TimeGMT();
   if(QuotaClockStepped(g_clock_tick_ms,g_clock_utc_s,now_tick,now_utc))
      Report("CLOCK_STEP");
   g_clock_tick_ms=now_tick;
   g_clock_utc_s=now_utc;
   QuotaJournalWrite(false);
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
   long now=(long)(NowMs()/1000);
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
      bool acquired=g_lease_state!=LEASE_OWNER;
      if(acquired)
         Report("LEASE_ACQUIRED");
      g_lease_state=LEASE_OWNER;
      g_lease_word=word;
      g_lease_refused=false;
      if(acquired)
         QuotaDecide();            // at every acquisition, never in Start: another guardian may have sent meanwhile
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

bool SameAccount(CJsonReader &json,const long expected)
  {
   long protocol=0;
   long login=0;
   return json.Integer("protocol",protocol) && protocol==expected && json.Integer("login",login) && login==g_login;
  }

//--- version: the one the mandate names, "" when it names none (the connector then refuses every entry)
bool ParseConfig(const string text,Rules &rules,long &magics[],string &version)
  {
   CJsonReader json;
   string word;
   long number=0;
   datetime instant=0;
   if(!json.Parse(text) || !SameAccount(json,PROTOCOL_CONFIG))
      return false;
   if(!json.Text("mandate_id",word) || !json.Integer("mandate_version",number) || number<1)
      return false;
   if(!json.Text("mandate_envelope_sha256",word) || StringLen(word)!=64)
      return false;
   if(!json.Text("written_at_utc",word) || !ParseUtc(word,instant))
      return false;
   if(!json.Integer("rules.heartbeat_stale_seconds",rules.stale_seconds))
      return false;
   if(rules.stale_seconds<15 || rules.stale_seconds>STALE_SECONDS_MAX)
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
   version="";
   if(!json.IsNull("rules.qualified_ea_version"))
     {
      if(!json.Text("rules.qualified_ea_version",version) || version=="" || StringLen(version)>16)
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
   string version;
   DefaultRules(rules);
   if(!ParseConfig(BytesToText(data),rules,magics,version))
     {
      g_rejected_sha=sha;
      Report("CONFIG_INVALID");
      return;
     }
   if(version!="" && version!=EA_VERSION)
     {
      g_rejected_sha=sha;          // signed for another guardian: the last valid rules and their fingerprint stay
      Report("CONFIG_VERSION_REFUSED");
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
   datetime instant=0;
   if(!json.Parse(text) || !SameAccount(json,PROTOCOL_BEAT))
      return false;
   beat.has_seen=!json.IsNull("lock_seen");
   if(json.Count()!=(beat.has_seen ? 8 : 7))
      return false;
   if(beat.has_seen)
     {
      //--- checked as an instant, then kept and compared as the text it is
      if(!json.Text("lock_seen.origin",beat.seen_origin) || beat.seen_origin==""
         || !json.Text("lock_seen.since_utc",beat.seen_since) || !ParseUtc(beat.seen_since,instant))
         return false;
     }
   if(!json.Integer("seq",beat.seq) || !json.Text("written_at_utc",word) || !ParseUtc(word,beat.written))
      return false;
   if(!json.Text("connector_state",word))
      return false;
   if(word!="STARTING" && word!="CONNECTED" && word!="DEGRADED" && word!="PAUSED" && word!="STOPPING")
      return false;
   beat.able=AbleState(word);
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
   current.able=false;
   ClearSeen(current);
   g_beat_alive=false;
   uchar data[];
   if(ReadCommonFile(g_prefix+"heartbeat.json",data)!=FILE_IS_READ || !ParseBeat(BytesToText(data),current))
      return;
   g_beat_alive=SignOfLife(g_last_read,current); // no wall clock here: a date proves nothing, a new heartbeat does
   g_last_read=current;
   g_last_read.valid=true;
   if(current.written>now+FUTURE_SKEW_SECONDS)
     {
      Report("HEARTBEAT_FROM_FUTURE");
      return;                      // doubtful clock: neither a sign of life nor a confirmation
     }
   current.valid=true;
   if(!g_beat.valid || current.seq!=g_beat.seq || current.written!=g_beat.written)
     {
      g_beat=current;
      g_beat_tick=NowMs();
     }
  }

//--- the larger of the written age and the time since the file last changed: a clock set back hides nothing
long BeatAge(const datetime now)
  {
   long waited=(NowMs()-g_beat_tick)/1000;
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
   if(!json.Parse(text) || json.Count()!=6 || !SameAccount(json,PROTOCOL_LOCK) || !json.Text("level",word))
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
   text+=IntegerToString(PROTOCOL_LOCK);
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

//--- the guardian only ever sets the strongest level; a new event always has a new instant and its own origin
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
   lock.origin=OwnLockOrigin(g_lease_token,NowMs());
   lock.reason=reason;
   g_lock.Hold(lock,now);
   Report(code);
   WriteLock(lock);                // on failure the memory holds it and the next pass writes it again
  }

//--- a price time other than the one of the last pass. Unread: taken for new, so the silence is counted
bool NewPrice(const string symbol)
  {
   MqlTick tick;
   if(!SymbolInfoTick(symbol,tick))
      return true;
   int count=ArraySize(g_prices);
   for(int i=0; i<count; i++)
      if(g_prices[i].symbol==symbol)
        {
         bool fresh=tick.time_msc!=g_prices[i].time_msc;
         g_prices[i].time_msc=tick.time_msc;
         return fresh;
        }
   ArrayResize(g_prices,count+1);
   g_prices[count].symbol=symbol;
   g_prices[count].time_msc=tick.time_msc;
   return false;                   // first price seen: nothing to compare, the schedule decides
  }

//--- surely closed: the broker schedule says so and no price moved. A new price means open whatever the schedule says,
//--- so a wrong clock of the computer cannot hold the count while the market moves (hypothesis H-GUARD-09)
bool MarketClosed(const string symbol)
  {
   bool fresh=NewPrice(symbol);
   datetime server=TimeTradeServer();
   MqlDateTime parts;
   if(fresh || server<=0 || !TimeToStruct(server,parts))
      return false;
   long opened[];
   long ended[];
   int week=0;
   for(int day=0; day<7; day++)
      for(int i=0; i<SESSIONS_PER_DAY_MAX; i++)
        {
         datetime from=0;
         datetime to=0;
         if(!SymbolInfoSessionTrade(symbol,(ENUM_DAY_OF_WEEK)day,i,from,to))
            break;
         week++;
         if(day!=parts.day_of_week)
            continue;
         int count=ArraySize(opened);
         ArrayResize(opened,count+1);
         ArrayResize(ended,count+1);
         opened[count]=(long)from;
         ended[count]=(long)to;
        }
   return ScheduleClosed(parts.hour*3600+parts.min*60+parts.sec,opened,ended,week);
  }

//--- every position and every pending order is looked at, so that each price is followed. Any doubt: not closed
bool EverythingClosed()
  {
   bool closed=PositionsTotal()+OrdersTotal()>0;
   for(int i=PositionsTotal()-1; i>=0; i--)
      if(PositionGetTicket(i)==0 || !MarketClosed(PositionGetString(POSITION_SYMBOL)))
         closed=false;
   for(int i=OrdersTotal()-1; i>=0; i--)
      if(OrderGetTicket(i)==0 || !MarketClosed(OrderGetString(ORDER_SYMBOL)))
         closed=false;
   return closed;
  }

void WatchSilence()
  {
   SilencePass(g_silence,NowMs(),g_beat_alive,EverythingClosed());
  }

//--- the alert follows the age of the heartbeat; the lock follows the silence counted while the guardian runs
void CheckOwnReasons(const datetime now)
  {
   bool stale=BeatAge(now)>g_rules.stale_seconds;
   if(stale)
      Report("HEARTBEAT_STALE");
   if(!g_configured)
      return;                      // without signed rules, alerts only
   if(g_rules.close_on_stale && SilenceActs(g_silence,g_rules.stale_seconds,PositionsTotal()+OrdersTotal()))
      SetOwnLock("LOCK_SET_STALE","battement de coeur perime",now);
   double level=AccountInfoDouble(ACCOUNT_MARGIN_LEVEL);
   if(g_rules.has_margin_rule && PositionsTotal()>0 && level>0.0 && level<g_rules.margin_level)
      SetOwnLock("LOCK_SET_MARGIN","niveau de marge sous le seuil d'urgence du mandat",now);
  }

//+------------------------------------------------------------------+
//| Closing. Requests respect the guardian share of the account      |
//| (ADR 0024 amended, E4): 0.15 per second, burst 1, 9 a minute,    |
//| counted by QuotaTake on the monotonic clock.                     |
//+------------------------------------------------------------------+
//--- on trial copies: nothing is kept before the journal holds the request (QuotaJournalWrite)
bool TakeTradeToken()
  {
   if(!g_quota_started || g_quota_failed)
      return false;
   g_trial_tokens=g_tokens;
   g_trial_tokens_tick=g_tokens_tick;
   ArrayResize(g_trial_sent,ArraySize(g_sent));
   ArrayCopy(g_trial_sent,g_sent);
   return QuotaTake(NowMs(),g_trial_tokens,g_trial_tokens_tick,g_trial_sent);
  }

int StateIndex(TicketState &list[],const ulong ticket)
  {
   int count=ArraySize(list);
   for(int i=0; i<count; i++)
      if(list[i].ticket==ticket)
        {
         list[i].seen=true;
         return i;
        }
   ArrayResize(list,count+1);
   list[count].ticket=ticket;
   list[count].seen=true;
   list[count].sent=false;
   list[count].unprotected=false;
   list[count].unprotected_since=0;
   list[count].next_try=0;
   list[count].failures=0;
   return count;
  }

int TicketIndex(const ulong ticket)
  {
   return StateIndex(g_tickets,ticket);
  }

int OrderIndex(const ulong ticket)
  {
   return StateIndex(g_orders,ticket);
  }

//--- after the reads of a pass: a ticket not seen is forgotten, and confirmed first when a request was sent for it and
//--- its selection fails, whatever closed it. After a failed read an unseen ticket proves nothing: none is forgotten
void ForgetGone(TicketState &list[],const bool read,const bool positions)
  {
   int kept=0;
   for(int i=0; i<ArraySize(list); i++)
     {
      bool keep=list[i].seen || !read;
      if(!keep && list[i].sent)
        {
         if(positions && !PositionSelectByTicket(list[i].ticket))
            Report("CLOSE_CONFIRMED");
         else
            if(!positions && !OrderSelect(list[i].ticket))
               Report("ORDER_DELETE_CONFIRMED");
            else
               keep=true;          // still there: the request is still due, within the quota
        }
      if(keep)
        {
         list[kept]=list[i];
         list[kept].seen=false;
         kept++;
        }
     }
   ArrayResize(list,kept);
  }

void ForgetClosedTickets()
  {
   ForgetGone(g_tickets,g_positions_read,true);
   ForgetGone(g_orders,g_orders_read,false);
  }

//+------------------------------------------------------------------+
//| Ability to close (protocol 2), read at each pass, needed or not: |
//| the connector refuses every entry while it is false. True does   |
//| not promise that a close will be executed (closed market, no     |
//| price, quota used up).                                           |
//+------------------------------------------------------------------+
void ReadTradeFlags(TradeFlags &flags)
  {
   flags.terminal_connected=TerminalInfoInteger(TERMINAL_CONNECTED)!=0;
   flags.terminal_trade_allowed=TerminalInfoInteger(TERMINAL_TRADE_ALLOWED)!=0;
   flags.mql_trade_allowed=MQLInfoInteger(MQL_TRADE_ALLOWED)!=0;
   flags.account_trade_allowed=AccountInfoInteger(ACCOUNT_TRADE_ALLOWED)!=0;
   flags.account_trade_expert=AccountInfoInteger(ACCOUNT_TRADE_EXPERT)!=0;
  }

bool CanClose(const TradeFlags &flags)
  {
   return flags.terminal_connected && flags.terminal_trade_allowed && flags.mql_trade_allowed
          && flags.account_trade_allowed && flags.account_trade_expert;
  }

//--- names of the missing permissions, for the event
string TradeFlagsOff()
  {
   string text="";
   if(!g_trade_flags.terminal_connected)
      text+="terminal_connected ";
   if(!g_trade_flags.terminal_trade_allowed)
      text+="terminal_trade_allowed ";
   if(!g_trade_flags.mql_trade_allowed)
      text+="mql_trade_allowed ";
   if(!g_trade_flags.account_trade_allowed)
      text+="account_trade_allowed ";
   if(!g_trade_flags.account_trade_expert)
      text+="account_trade_expert ";
   StringTrimRight(text);
   return text;
  }

string TradeFlagsJson()
  {
   string text="{\"terminal_connected\":"+(g_trade_flags.terminal_connected ? "true" : "false");
   text+=",\"terminal_trade_allowed\":"+(g_trade_flags.terminal_trade_allowed ? "true" : "false");
   text+=",\"mql_trade_allowed\":"+(g_trade_flags.mql_trade_allowed ? "true" : "false");
   text+=",\"account_trade_allowed\":"+(g_trade_flags.account_trade_allowed ? "true" : "false");
   text+=",\"account_trade_expert\":"+(g_trade_flags.account_trade_expert ? "true" : "false");
   return text+"}";
  }

//+------------------------------------------------------------------+
//| A close names its position by ticket: this supposes the hedging  |
//| mode. Outside it, or when it is not read, no request leaves and  |
//| no status is written; nothing is final (hypothesis H-GUARD-10).  |
//| A failed read gives 0, the netting mode, maybe without an error: |
//| the mode counts only between two reads of the same login.        |
//+------------------------------------------------------------------+
HEDGING_READ ReadHedging()
  {
   long number=0;
   long mode=-1;
   long again=0;
   bool read=ReadAccount(ACCOUNT_LOGIN,number) && ReadAccount(ACCOUNT_MARGIN_MODE,mode);
   if(!ReadAccount(ACCOUNT_LOGIN,again) || !read || number!=g_login || again!=g_login)
      return HEDGING_UNREAD;
   return mode==ACCOUNT_MARGIN_MODE_RETAIL_HEDGING ? HEDGING_ON : HEDGING_OFF;
  }

//--- told from the first reading, the same word once a minute at most; a window opens when the mode is lost
void WatchHedging()
  {
   HEDGING_READ last=g_hedging;
   g_hedging=ReadHedging();
   bool changed=g_hedging!=last;
   if(g_hedging==HEDGING_ON)
     {
      if(changed)
         Report("ACCOUNT_HEDGING");
      return;
     }
   Report(g_hedging==HEDGING_OFF ? "ACCOUNT_NOT_HEDGING" : "ACCOUNT_MODE_UNREADABLE");
   if(changed)
      Alert(g_hedging==HEDGING_OFF ?
            "TraderIA guardian: account not in hedging mode, this guardian closes nothing" :
            "TraderIA guardian: account mode unreadable, this guardian closes nothing until it is read");
  }

//--- every change is published, even two within a minute
void WatchTrading()
  {
   WatchHedging();
   ReadTradeFlags(g_trade_flags);
   bool able=CanClose(g_trade_flags);
   if(g_trade_known && able==g_can_close)
      return;
   g_trade_known=true;
   g_can_close=able;
   if(able)
      Report("TRADE_ENABLED","",true);
   else
      Report("TRADE_DISABLED",TradeFlagsOff(),true);
  }

//--- one request, written in the journal first, then a growing pause for this ticket if it fails: a closed market is
//--- not hammered. Done means sent, not closed: the confirmation comes from ForgetGone. The mode is read again here
void SendOnce(const MqlTradeRequest &request,TicketState &state,const string done,const string failed)
  {
   long now=NowMs();
   if(now<state.next_try || !ClaimLease() || ReadHedging()!=HEDGING_ON || !TakeTradeToken())
      return;
   if(!QuotaJournalWrite(true))
      return;                      // not written, not sent: a request counts once the journal holds it
   MqlTradeResult result={};
   bool sent=OrderSend(request,result);
   if(sent && (result.retcode==TRADE_RETCODE_DONE || result.retcode==TRADE_RETCODE_DONE_PARTIAL
               || result.retcode==TRADE_RETCODE_PLACED))
     {
      state.failures=0;
      state.next_try=now+1000;
      state.sent=true;
      Report(done,request.symbol);
      return;
     }
   state.failures++;
   long pause=1000;
   for(int i=1; i<state.failures && pause<MAX_RETRY_MS; i++)
      pause*=2;
   if(pause>MAX_RETRY_MS || result.retcode==TRADE_RETCODE_MARKET_CLOSED)
      pause=MAX_RETRY_MS;
   state.next_try=now+pause;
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
   SendOnce(request,g_tickets[index],done,failed);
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
      int index=OrderIndex(ticket);
      SendOnce(request,g_orders[index],"ORDER_DELETE_SENT","DELETE_FAILED");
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
   long now=NowMs();
   g_positions_read=true;
   for(int i=PositionsTotal()-1; i>=0; i--)
     {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0)
        {
         g_positions_read=false;   // a ticket not read: no confirmation and no forgetting in this pass
         continue;
        }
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

//--- every pass, before the forgetting: a delete is confirmed only once its order is gone
void WatchOrders()
  {
   g_orders_read=true;
   for(int i=OrdersTotal()-1; i>=0; i--)
     {
      ulong ticket=OrderGetTicket(i);
      if(ticket==0)
        {
         g_orders_read=false;
         continue;
        }
      OrderIndex(ticket);
     }
  }

//--- under the strongest lock everything is closed; otherwise only managed positions left without a stop
void Protect(const int without_stop)
  {
   bool close_all=g_lock.Level()==LEVEL_CLOSE;
   bool needed=close_all && PositionsTotal()+OrdersTotal()>0;
   if(!close_all)
      needed=g_configured && without_stop>0;
   if(!needed)
      return;
   if(!g_can_close)
     {
      Report("TRADE_DISABLED",TradeFlagsOff());
      return;                      // told again each minute while something is left to close
     }
   long now=NowMs();
   for(int i=PositionsTotal()-1; i>=0; i--)
     {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0)
         continue;
      int index=TicketIndex(ticket);
      if(close_all)
        {
         CloseSelectedPosition(ticket,index,"CLOSE_SENT","CLOSE_FAILED");
         continue;
        }
      if(!g_tickets[index].unprotected || !IsManaged(PositionGetInteger(POSITION_MAGIC)))
         continue;
      if(now-g_tickets[index].unprotected_since>=g_rules.unprotected_seconds*1000)
         CloseSelectedPosition(ticket,index,"UNPROTECTED_CLOSE_SENT","UNPROTECTED_CLOSE_FAILED");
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
   if(g_hedging!=HEDGING_ON)
      return;                      // an old status makes the connector refuse every entry
   int level=g_lock.Level();
   if(g_lock_unreadable && level<LEVEL_PAUSE)
      level=LEVEL_PAUSE;           // something is written there: no entry until it is understood
   long age=PublishedBeatAge(g_beat.valid,BeatAge(now));
   if(age<0)
      age=0;
   string margin="null";
   if(AccountInfoDouble(ACCOUNT_MARGIN)>0.0)
      margin="\""+DoubleToString(AccountInfoDouble(ACCOUNT_MARGIN_LEVEL),2)+"\"";
   string config="null";
   if(g_configured)
      config=JsonText(g_config_sha);
   string text="{\"protocol\":";
   text+=IntegerToString(PROTOCOL_STATUS);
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
   text+=",\"can_close\":"+(g_can_close ? "true" : "false");
   text+=",\"trade_flags\":"+TradeFlagsJson();
   text+=",\"guardian_magic\":"+IntegerToString(GuardianMagic);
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
   g_quota_mark=StringSubstr(g_account_key,0,LEASE_NAME_HEX);
   g_quota_name=QUOTA_NAME_PREFIX+StringSubstr(g_account_key,0,LEASE_NAME_HEX)+".json";
   g_beat.valid=false;
   g_beat.seq=0;
   g_beat.written=0;
   g_beat.level=LEVEL_NONE;
   g_beat.able=false;
   ClearSeen(g_beat);
   g_last_read.valid=false;
   g_beat_tick=NowMs();
   SilenceStart(g_silence,g_beat_tick);
   g_tokens_tick=g_beat_tick;
   Report("GUARDIAN_STARTED",EA_VERSION+" "+SOURCE_MARK);
  }

//--- also called after a change of symbol, timeframe or inputs, with every global kept. The rules are read again,
//--- so that the published fingerprint is always the one of the rules applied. The lock, the last heartbeat, the
//--- silence counted and the request quota stay: a chart change must not make the guardian forget them.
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
   QuotaJournalAlive();            // the beat of the holder: a failed write forbids every request until one succeeds
   datetime now=TimeGMT();
   BeatRecord beat;
   ReadConfig();
   ReadBeat(now,beat);
   WatchSilence();
   FollowLock(beat,now);
   CheckOwnReasons(now);
   int without_stop=WatchStops();
   WatchOrders();
   WatchTrading();
   Protect(without_stop);
   ForgetClosedTickets();
   WriteStatus(without_stop,now);
  }
//+------------------------------------------------------------------+
