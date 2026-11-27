//! Native AT-SPI event loop and ephemeral glyph animation state.
use super::*;
use serde_json::{json,Value};
use std::{cell::RefCell,ffi::{CString,c_char,c_void},io::{Read,Write},os::unix::net::UnixStream,
    path::PathBuf,ptr,sync::atomic::{AtomicBool,Ordering},time::{Duration,Instant,SystemTime,UNIX_EPOCH}};

#[link(name="atspi")]
extern "C" {
    fn atspi_init() -> i32;
    fn atspi_set_timeout(value:i32,startup:i32);
    fn atspi_accessible_get_text_iface(obj:*mut c_void) -> *mut c_void;
}
#[link(name="gobject-2.0")]
extern "C" {fn g_object_ref(obj:*mut c_void)->*mut c_void;}
#[link(name="glib-2.0")]
extern "C" {
    fn g_main_loop_new(ctx:*mut c_void,running:i32)->*mut c_void;
    fn g_main_loop_run(main:*mut c_void);
    fn g_main_loop_quit(main:*mut c_void);
    fn g_main_loop_unref(main:*mut c_void);
    fn g_timeout_add(interval:u32,callback:unsafe extern "C" fn(*mut c_void)->i32,data:*mut c_void)->u32;
}
static STOP:AtomicBool=AtomicBool::new(false);
extern "C" fn stop_signal(_:i32){STOP.store(true,Ordering::SeqCst);}

struct Obj(*mut c_void);
impl Clone for Obj {fn clone(&self)->Self {unsafe {g_object_ref(self.0)};Self(self.0)}}
impl Drop for Obj {fn drop(&mut self){if !self.0.is_null(){unsafe {g_object_unref(self.0)}}}}
impl PartialEq for Obj {fn eq(&self,other:&Self)->bool{self.0==other.0}}
struct Event {kind:String,source:Obj,a:i32,b:i32}
thread_local! {static QUEUE:RefCell<VecDeque<Event>>=const {RefCell::new(VecDeque::new())};
               static OVERFLOW:RefCell<bool>=const {RefCell::new(false)};}
unsafe extern "C" fn incoming(kind:*const c_char,source:*mut c_void,a:i32,b:i32,_:*mut c_void) {
    if kind.is_null() || source.is_null(){return;}
    let Ok(kind)=CStr::from_ptr(kind).to_str() else {return;};
    let obj=Obj(g_object_ref(source));
    QUEUE.with(|q| {let mut q=q.borrow_mut();if q.len()<512 {q.push_back(Event{kind:kind.to_owned(),source:obj,a,b});}
                    else {OVERFLOW.with(|flag|*flag.borrow_mut()=true);}});
}

#[derive(Clone)]
struct Record {id:u64,offset:i32,born:f64,source:Obj,rect:Option<Rect>,mask:Option<String>,dirty:bool}
struct Backend {
    cfg:Value, dir:PathBuf, events:UnixStream, eventbuf:Vec<u8>, monitors:Value,
    records:Vec<Record>, source:Option<Obj>, signature:Option<Value>, field:Option<Rect>, mode:i32,
    serial:u64, pending:Option<Instant>, next_tick:Instant, cursor:usize, mainloop:*mut c_void,
    diagnostic:bool,
}
fn now_ms()->f64 {SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64()*1000.0}
fn arr2(v:&Value,key:&str)->Option<(i32,i32)>{let a=v.get(key)?.as_array()?;Some((i32::try_from(a.first()?.as_i64()?).ok()?,i32::try_from(a.get(1)?.as_i64()?).ok()?))}
fn window_rect(w:&Value)->Option<Rect>{let (x,y)=arr2(w,"at")?;let (w,h)=arr2(w,"size")?;Some(Rect{x,y,w,h})}
fn signature(w:&Value)->Value {json!([w.get("address"),w.get("pid"),w.get("at"),w.get("size"),w.get("monitor"),w.get("workspace").and_then(|x|x.get("id")),w.get("fullscreen"),w.get("xwayland")])}
fn query(dir:&std::path::Path,name:&str)->Option<Value> {
    let mut socket=UnixStream::connect(dir.join(".socket.sock")).ok()?;
    socket.set_read_timeout(Some(Duration::from_millis(150))).ok()?;
    socket.set_write_timeout(Some(Duration::from_millis(150))).ok()?;
    socket.write_all(format!("j/{name}").as_bytes()).ok()?;
    let mut buf=Vec::new();socket.take(1_048_577).read_to_end(&mut buf).ok()?;
    if buf.len()>1_048_576 {return None;} serde_json::from_slice(&buf).ok()
}
fn monitors(dir:&std::path::Path)->Option<Value>{
    let list=query(dir,"monitors")?;let mut out=Vec::new();
    for m in list.as_array()? {
        let (mut w,mut h)=(m.get("width")?.as_f64()?,m.get("height")?.as_f64()?);
        let scale=m.get("scale")?.as_f64()?;if scale<=0.0{return None;}
        if m.get("transform")?.as_i64()?%2!=0 {std::mem::swap(&mut w,&mut h);}
        out.push(json!({"name":m.get("name")?,"x":m.get("x")?,"y":m.get("y")?,"width":w/scale,"height":h/scale,"scale":scale}));
    } Some(Value::Array(out))
}
fn role(obj:&Obj)->Option<i32>{unsafe {let mut err=ErrorRef(ptr::null_mut());let r=atspi_accessible_get_role(obj.0,&mut err.0);if err.0.is_null(){Some(r)}else{None}}}
fn parent(obj:&Obj)->Option<Obj>{unsafe{let mut err=ErrorRef(ptr::null_mut());let p=atspi_accessible_get_parent(obj.0,&mut err.0);if err.0.is_null() && !p.is_null(){Some(Obj(p))}else{None}}}
fn state(obj:&Obj,kind:i32)->bool{unsafe{let s=ObjectRef(atspi_accessible_get_state_set(obj.0));!s.0.is_null() && atspi_state_set_contains(s.0,kind)!=0}}
fn toolkit(obj:&Obj)->Option<String>{unsafe{let mut err=ErrorRef(ptr::null_mut());let app=ObjectRef(atspi_accessible_get_application(obj.0,&mut err.0));if app.0.is_null()||!err.0.is_null(){return None;}
    let p=atspi_accessible_get_toolkit_name(app.0,&mut err.0);if p.is_null()||!err.0.is_null(){if !p.is_null(){g_free(p.cast());}return None;}
    let result=CStr::from_ptr(p).to_string_lossy().to_ascii_lowercase();g_free(p.cast());Some(result)}}

impl Backend {
 fn num(&self,key:&str)->f64 {self.cfg.get(key).and_then(Value::as_f64).unwrap_or(0.0)}
 fn active(&self)->Option<Value>{let w=query(&self.dir,"activewindow")?;
    if !w.get("mapped")?.as_bool()? || w.get("hidden").and_then(Value::as_bool).unwrap_or(false) || window_rect(&w).is_none(){return None;}
    let classes=self.cfg.get("include_classes")?.as_array()?;
    if !classes.is_empty() && !classes.iter().any(|c|Some(c)==w.get("class")){return None;}Some(w)}
 fn eligible(&self,s:&Obj,w:&Value)->bool{let Some(pid)=w.get("pid").and_then(Value::as_u64).and_then(|v|u32::try_from(v).ok()) else{return false;};unsafe{typeglow_atspi_eligible(s.0,pid)!=0}}
 fn insertion_source(&self,s:&Obj,w:&Value)->Option<Obj>{
    if self.eligible(s,w){return Some(s.clone());}
    if role(s)?==40 || toolkit(s)?.as_str()!="chromium" || !state(s,30) || !state(s,25){return None;}
    let mut node=parent(s)?;
    for _ in 0..32 {let r=role(&node)?;if r==75||r==40{return None;}
        if state(&node,12) && self.eligible(&node,w){return Some(node);} node=parent(&node)?;}
    None
 }
 fn context(&self,s:&Obj,w:&Value)->Option<FieldContext>{let mut out=FieldContext{mode:0,coords:0,dx:0,dy:0,field:Rect{x:0,y:0,w:0,h:0},mapped:Rect{x:0,y:0,w:0,h:0}};
    let ok=unsafe{typeglow_atspi_context(s.0,window_rect(w)?,w.get("xwayland").and_then(Value::as_bool).unwrap_or(false),&mut out)};if ok==0{None}else{Some(out)}}
 fn glyph(&self,s:&Obj,offset:i32,c:&FieldContext)->Result<Option<Rect>,()> {unsafe{
    let t=ObjectRef(atspi_accessible_get_text_iface(s.0));if t.0.is_null(){return Err(());}
    let mut r=Rect{x:0,y:0,w:0,h:0};let status=typeglow_atspi_glyph(t.0,offset,c.coords,c.dx,c.dy,c.field,&mut r);
    if status<0{Err(())}else if status==0{Ok(None)}else{Ok(Some(r))}}}
 fn note(&self,reason:&str){if self.diagnostic{eprintln!("typeglow: {reason}");}}
 fn emit(&self){let glows:Vec<Value>=self.records.iter().filter_map(|r|{let b=r.rect?;Some(json!({"id":r.id,"x":b.x,"y":b.y,"w":b.w,"h":b.h,"born":r.born,"mask":r.mask.as_ref()?}))}).collect();
    let out=json!({"op":"state","glows":glows,"monitors":self.monitors,"color":self.cfg["color"],"duration":self.cfg["duration"],"intensity":self.cfg["intensity"],"radius":self.cfg["radius"]});
    let stdout=std::io::stdout();let mut lock=stdout.lock();if serde_json::to_writer(&mut lock,&out).is_ok(){let _=writeln!(lock);}}
 fn clear(&mut self,reason:&str){let had=!self.records.is_empty();self.records.clear();self.source=None;self.signature=None;self.field=None;self.mode=0;self.pending=None;if had{self.note(reason);self.emit();}}
 fn event(&mut self,e:Event){
    if e.kind=="object:state-changed:focused" {if e.a!=0 || self.source.as_ref()==Some(&e.source){self.clear("focus-change");}return;}
    if e.kind.starts_with("object:text-changed:") {
        let insert=e.kind.starts_with("object:text-changed:insert");let delete=e.kind.starts_with("object:text-changed:delete");if !insert&&!delete{return;}
        let Some(w)=self.active() else {self.clear("inactive");return;};
        let Some(source)=self.insertion_source(&e.source,&w) else {if self.source.as_ref()==Some(&e.source){self.clear("ineligible-field");}return;};
        let sig=signature(&w);if self.source.as_ref()!=Some(&source)||self.signature.as_ref()!=Some(&sig){self.clear("field-change");self.source=Some(source.clone());self.signature=Some(sig);}
        if e.a<0||e.b<=0{return;}
        let mut kept=Vec::with_capacity(self.records.len());
        for mut r in self.records.drain(..) {
            if r.source==e.source {
                if r.offset>=e.a.saturating_sub(2){r.dirty=true;}
                let next=typeglow_edit_offset(r.offset as i64,e.a as i64,e.b as i64,insert);
                if next<0 {continue;} if let Ok(next)=i32::try_from(next){r.offset=next;}else{continue;}
            } else if e.source!=source {r.dirty=true;}
            kept.push(r);
        } self.records=kept;
        if insert {let born=now_ms();let max=self.num("max_glows") as i32;
            for off in e.a..e.a.saturating_add(e.b.min(max)) {self.serial=self.serial.wrapping_add(1);self.records.push(Record{id:self.serial,offset:off,born,source:e.source.clone(),rect:None,mask:None,dirty:false});}
            let excess=self.records.len().saturating_sub(max as usize);if excess>0{self.records.drain(..excess);}
        } else {self.emit();}
        if self.pending.is_none(){self.pending=Some(Instant::now()+Duration::from_millis(self.num("settle_ms") as u64));}
    } else if self.source.as_ref()==Some(&e.source) && (e.kind.starts_with("object:visible-data-changed")||e.kind.starts_with("object:bounds-changed")) && self.pending.is_none(){self.clear("layout-change");}
 }
 fn capture(&self,rects:&[Rect],window:&Value)->Option<Vec<Option<String>>>{
    if rects.is_empty(){return Some(Vec::new());}
    let x=rects.iter().map(|r|r.x).min()?;let y=rects.iter().map(|r|r.y).min()?;
    let right=rects.iter().map(|r|(r.x as i64)+(r.w as i64)).max()?;
    let bottom=rects.iter().map(|r|(r.y as i64)+(r.h as i64)).max()?;
    let width=u32::try_from(right-x as i64).ok()?;let height=u32::try_from(bottom-y as i64).ok()?;
    let wr=window_rect(window)?;let lx=x.checked_sub(wr.x)?;let ly=y.checked_sub(wr.y)?;
    if lx<0||ly<0||lx as i64+width as i64>wr.w as i64||ly as i64+height as i64>wr.h as i64{return None;}
    let id=CString::new(window.get("stableId")?.as_str()?).ok()?;
    let boxes:Vec<Rect>=rects.iter().map(|r|Rect{x:r.x-x,y:r.y-y,..*r}).collect();
    let mut out=CaptureGuard(CaptureBuffer{data:ptr::null_mut(),len:0});
    if unsafe{typeglow_capture_masks(id.as_ptr(),lx,ly,width,height,boxes.as_ptr(),boxes.len(),&mut out.0)}==0{return None;}
    let data=unsafe{std::slice::from_raw_parts(out.0.data,out.0.len)};
    let masks:Vec<Option<String>>=serde_json::from_slice(data).ok()?;
    if masks.len()!=rects.len(){return None;}Some(masks)
 }
 fn refresh(&mut self)->Result<(),()> {
    self.pending=None;
    let source=self.source.clone().ok_or(())?;let sig=self.signature.clone().ok_or(())?;
    let w=self.active().ok_or(())?;if signature(&w)!=sig || !self.eligible(&source,&w){return Err(());}
    let context=self.context(&source,&w).ok_or(())?;
    let mut records=self.records.clone();
    let anchors:Vec<Record>=records.iter().filter(|r|r.rect.is_some()&&!r.dirty).cloned().collect();
    let checks:Vec<&Record>=if anchors.len()>1 {vec![&anchors[0],&anchors[anchors.len()-1]]} else {anchors.iter().collect()};
    for anchor in checks {if self.glyph(&anchor.source,anchor.offset,&context)?!=anchor.rect {records.retain(|r|r.rect.is_none());break;}}
    let mut kept=Vec::new();let mut need=Vec::new();let mut rects=Vec::new();
    for mut record in records {
        let rect=if record.dirty || record.rect.is_none(){self.glyph(&record.source,record.offset,&context)?}else{record.rect};
        if let Some(rect)=rect {
            if record.mask.is_none() || record.rect.is_some_and(|old|old.w!=rect.w||old.h!=rect.h){need.push(kept.len());rects.push(rect);}
            record.rect=Some(rect);record.dirty=false;kept.push(record);
        }
    }
    let masks=self.capture(&rects,&w).ok_or(())?;
    let after=self.active().ok_or(())?;if signature(&after)!=sig||!self.eligible(&source,&after){return Err(());}
    // Events arriving during synchronous D-Bus and capture requests must be
    // handled before showing coordinates which may already be stale.
    if OVERFLOW.with(|v|*v.borrow()) || QUEUE.with(|q|!q.borrow().is_empty()) {
        self.pending=Some(Instant::now()+Duration::from_millis(self.num("settle_ms") as u64));return Ok(());
    }
    for (index,mask) in need.into_iter().zip(masks){kept[index].mask=mask;}
    let duration=self.num("duration");let now=now_ms();kept.retain(|r|r.mask.is_some()&&now-r.born<duration);
    self.records=kept;self.field=Some(context.mapped);self.mode=context.mode;
    self.note("validated");self.emit();if self.records.is_empty(){self.clear("empty");}Ok(())
 }
 fn tick(&mut self)->Result<(),()> {
    if self.records.is_empty(){return Ok(());}
    let now=now_ms();let duration=self.num("duration");let before=self.records.len();
    self.records.retain(|r|now-r.born<duration);if before!=self.records.len(){self.emit();}
    if self.records.is_empty(){self.clear("expired");return Ok(());}
    let source=self.source.clone().ok_or(())?;let w=self.active().ok_or(())?;
    if self.signature.as_ref()!=Some(&signature(&w))||!self.eligible(&source,&w){return Err(());}
    if self.pending.is_none(){let context=self.context(&source,&w).ok_or(())?;
        if Some(context.mapped)!=self.field||context.mode!=self.mode{return Err(());}
        let count=self.records.len();let mut indices=vec![0,count-1];
        for i in 0..count.min(4){indices.push((self.cursor+i)%count);}self.cursor=(self.cursor+4)%count;
        indices.sort_unstable();indices.dedup();
        for index in indices {let r=&self.records[index];if self.glyph(&r.source,r.offset,&context)?!=r.rect{return Err(());}}
    } Ok(())
 }
 fn compositor_events(&mut self)->bool {
    let mut buf=[0u8;65536];
    loop {match self.events.read(&mut buf){
        Ok(0)=>return false,
        Ok(n)=>{self.eventbuf.extend_from_slice(&buf[..n]);if self.eventbuf.len()>262144{return false;}},
        Err(e) if e.kind()==std::io::ErrorKind::WouldBlock=>break,
        Err(_)=>return false,
    }}
    while let Some(end)=self.eventbuf.iter().position(|b|*b==b'\n') {
        let line:Vec<u8>=self.eventbuf.drain(..=end).collect();let kind=line.split(|b|*b==b'>').next().unwrap_or_default();
        if [b"activewindowv2".as_slice(),b"workspacev2",b"focusedmon",b"closewindow",b"fullscreen",b"movewindowv2",b"openlayer",b"lockgroups",b"monitoraddedv2",b"monitorremoved",b"configreloaded"].contains(&kind) {self.clear("compositor-change");}
        if [b"monitoraddedv2".as_slice(),b"monitorremoved",b"configreloaded"].contains(&kind){if let Some(m)=monitors(&self.dir){self.monitors=m;self.emit();}else{return false;}}
    }true
 }
 fn drive(&mut self)->bool {
    if STOP.load(Ordering::SeqCst){return false;}
    if !self.compositor_events(){self.clear("compositor-disconnected");return false;}
    if OVERFLOW.with(|v|std::mem::take(&mut *v.borrow_mut())){self.clear("event-overflow");QUEUE.with(|q|q.borrow_mut().clear());}
    loop {let e=QUEUE.with(|q|q.borrow_mut().pop_front());match e {Some(e)=>self.event(e),None=>break,}}
    if self.pending.is_some_and(|deadline|Instant::now()>=deadline) && self.refresh().is_err(){self.clear("unreliable-coordinates");}
    if Instant::now()>=self.next_tick {self.next_tick=Instant::now()+Duration::from_millis(45);if self.tick().is_err(){self.clear("geometry-unavailable");}}
    true
 }
}

unsafe extern "C" fn drive(data:*mut c_void)->i32 {
    let backend=&mut *(data as *mut Backend);
    if backend.drive(){1}else{g_main_loop_quit(backend.mainloop);0}
}
fn valid_config(v:&Value)->bool {
    for (key,low,high) in [("duration",100.,5000.),("intensity",0.,1.),("radius",1.,64.),("max_glows",1.,256.),("settle_ms",1.,100.)] {
        if !v.get(key).and_then(Value::as_f64).is_some_and(|n|n.is_finite()&&n>=low&&n<=high){return false;}
    }
    let color=v.get("color").and_then(Value::as_str).unwrap_or("").as_bytes();
    color.len()==7 && color[0]==b'#' && color[1..].iter().all(u8::is_ascii_hexdigit) &&
        v.get("include_classes").and_then(Value::as_array).is_some_and(|a|a.iter().all(Value::is_string))
}
fn run()->Option<()> {
    let root=PathBuf::from(std::env::var_os("TYPEGLOW_SERVICE_ROOT")?);
    let path=std::env::var_os("TYPEGLOW_CONFIG").map(PathBuf::from).unwrap_or_else(||root.join("config.json"));
    let mut cfg:Value=serde_json::from_slice(&std::fs::read(path).ok()?).ok()?;if !valid_config(&cfg){return None;}
    for key in ["duration","max_glows","settle_ms"] {cfg[key]=json!(cfg[key].as_f64()? as u64);}
    let dir=PathBuf::from(std::env::var_os("XDG_RUNTIME_DIR")?).join("hypr").join(std::env::var_os("HYPRLAND_INSTANCE_SIGNATURE")?);
    let monitors=monitors(&dir)?;let events=UnixStream::connect(dir.join(".socket2.sock")).ok()?;events.set_nonblocking(true).ok()?;
    unsafe{atspi_init();atspi_set_timeout(120,250);libc::signal(libc::SIGTERM,stop_signal as *const () as libc::sighandler_t);libc::signal(libc::SIGINT,stop_signal as *const () as libc::sighandler_t);}
    let listener=unsafe{typeglow_events_start(Some(incoming),ptr::null_mut())};if listener.is_null(){return None;}
    let mainloop=unsafe{g_main_loop_new(ptr::null_mut(),0)};if mainloop.is_null(){unsafe{typeglow_events_stop(listener)};return None;}
    let mut backend=Box::new(Backend{cfg,dir,events,eventbuf:Vec::new(),monitors,records:Vec::new(),source:None,signature:None,field:None,mode:0,serial:0,pending:None,next_tick:Instant::now()+Duration::from_millis(45),cursor:0,mainloop,diagnostic:std::env::var("TYPEGLOW_DIAGNOSTIC").ok().as_deref()==Some("1")});
    backend.emit();unsafe{g_timeout_add(1,drive,(&mut *backend as *mut Backend).cast());g_main_loop_run(mainloop);typeglow_events_stop(listener);g_main_loop_unref(mainloop);}
    backend.clear("stopped");QUEUE.with(|q|q.borrow_mut().clear());Some(())
}
pub fn main()->i32 {if run().is_some(){0}else{eprintln!("typeglow: startup failed; check dependencies, config and Hyprland session");1}}
