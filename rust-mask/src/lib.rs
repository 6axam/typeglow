use std::collections::VecDeque;
use std::collections::{HashMap, HashSet};
use std::ffi::{c_char, CStr};
use std::ffi::c_void;
use std::io::{Read, Write};
use std::os::unix::net::UnixStream;
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::time::{Duration, Instant};
use base64::{engine::general_purpose::STANDARD, Engine as _};
pub mod backend;

#[link(name="atspi")]
extern "C" {
    fn atspi_accessible_get_state_set(obj:*mut c_void) -> *mut c_void;
    fn atspi_state_set_contains(set:*mut c_void,state:i32) -> i32;
    fn atspi_accessible_get_application(obj:*mut c_void, error:*mut *mut c_void) -> *mut c_void;
    fn atspi_accessible_get_process_id(obj:*mut c_void, error:*mut *mut c_void) -> u32;
    fn atspi_accessible_get_role(obj:*mut c_void, error:*mut *mut c_void) -> i32;
    fn atspi_accessible_get_attributes(obj:*mut c_void, error:*mut *mut c_void) -> *mut c_void;
    fn atspi_accessible_get_parent(obj:*mut c_void, error:*mut *mut c_void) -> *mut c_void;
    fn atspi_accessible_get_toolkit_name(obj:*mut c_void,error:*mut *mut c_void) -> *mut c_char;
    fn atspi_accessible_get_component_iface(obj:*mut c_void) -> *mut c_void;
    fn atspi_component_get_extents(obj:*mut c_void,coords:i32,error:*mut *mut c_void) -> *mut Rect;
    fn atspi_text_get_character_count(obj:*mut c_void,error:*mut *mut c_void) -> i32;
    fn atspi_text_get_text(obj:*mut c_void,start:i32,end:i32,error:*mut *mut c_void) -> *mut c_char;
    fn atspi_text_get_character_extents(obj:*mut c_void,offset:i32,coords:i32,error:*mut *mut c_void) -> *mut Rect;
    fn atspi_text_get_offset_at_point(obj:*mut c_void,x:i32,y:i32,coords:i32,error:*mut *mut c_void) -> i32;
    fn atspi_rect_get_type() -> usize;
    fn atspi_event_get_type() -> usize;
    fn atspi_event_listener_new(callback:unsafe extern "C" fn(*mut NativeEvent,*mut c_void),data:*mut c_void,destroy:Option<unsafe extern "C" fn(*mut c_void)>) -> *mut c_void;
    fn atspi_event_listener_register(listener:*mut c_void,kind:*const c_char,error:*mut *mut c_void) -> i32;
    fn atspi_event_listener_deregister(listener:*mut c_void,kind:*const c_char,error:*mut *mut c_void) -> i32;
}
#[link(name="gobject-2.0")]
extern "C" { fn g_object_unref(obj:*mut c_void); fn g_boxed_free(kind:usize,ptr:*mut c_void); }
#[link(name="glib-2.0")]
extern "C" {
    fn g_error_free(error:*mut c_void);
    fn g_free(ptr:*mut c_void);
    fn g_hash_table_unref(table:*mut c_void);
    fn g_hash_table_foreach(table:*mut c_void, callback:unsafe extern "C" fn(*mut c_void,*mut c_void,*mut c_void), data:*mut c_void);
}

struct ObjectRef(*mut c_void);
impl Drop for ObjectRef {fn drop(&mut self) {if !self.0.is_null() {unsafe {g_object_unref(self.0)}}}}
struct ErrorRef(*mut c_void);
impl Drop for ErrorRef {fn drop(&mut self) {if !self.0.is_null() {unsafe {g_error_free(self.0)}}}}

#[repr(C)]
pub struct NativeEvent {kind:*const c_char,source:*mut c_void,detail1:i32,detail2:i32}
type EventCallback=unsafe extern "C" fn(*const c_char,*mut c_void,i32,i32,*mut c_void);
pub struct EventListener {listener:*mut c_void, callback:EventCallback, user_data:*mut c_void, registered:usize}
static EVENT_TYPES:[&[u8];4]=[b"object:text-changed\0",b"object:state-changed:focused\0",b"object:visible-data-changed\0",b"object:bounds-changed\0"];

unsafe extern "C" fn forward_event(event:*mut NativeEvent,data:*mut c_void) {
    if !event.is_null() {
        if !data.is_null() && !(*event).kind.is_null() && !(*event).source.is_null() {
            let ctx=&*(data as *const EventListener);
            (ctx.callback)((*event).kind,(*event).source,(*event).detail1,(*event).detail2,ctx.user_data);
        }
        g_boxed_free(atspi_event_get_type(),event.cast());
    }
}
#[no_mangle]
pub unsafe extern "C" fn typeglow_events_start(callback:Option<EventCallback>,user_data:*mut c_void) -> *mut EventListener {
    let Some(callback)=callback else {return std::ptr::null_mut();};
    let mut context=Box::new(EventListener{listener:std::ptr::null_mut(),callback,user_data,registered:0});
    let ptr=&mut *context as *mut EventListener;
    context.listener=atspi_event_listener_new(forward_event,ptr.cast(),None);
    if context.listener.is_null() {return std::ptr::null_mut();}
    for kind in EVENT_TYPES {
        let mut error=ErrorRef(std::ptr::null_mut());
        if atspi_event_listener_register(context.listener,kind.as_ptr().cast(),&mut error.0)==0 || !error.0.is_null() {
            for prior in EVENT_TYPES.iter().take(context.registered) {
                let mut ignored=ErrorRef(std::ptr::null_mut());
                atspi_event_listener_deregister(context.listener,prior.as_ptr().cast(),&mut ignored.0);
            }
            g_object_unref(context.listener);
            return std::ptr::null_mut();
        }
        context.registered+=1;
    }
    Box::into_raw(context)
}
#[no_mangle]
pub unsafe extern "C" fn typeglow_events_stop(context:*mut EventListener) {
    if context.is_null() {return;}
    let context=Box::from_raw(context);
    for kind in EVENT_TYPES.iter().take(context.registered) {
        let mut error=ErrorRef(std::ptr::null_mut());
        atspi_event_listener_deregister(context.listener,kind.as_ptr().cast(),&mut error.0);
    }
    g_object_unref(context.listener);
}
unsafe extern "C" fn check_password_attribute(_key:*mut c_void,value:*mut c_void,data:*mut c_void) {
    if !value.is_null() {
        let value=CStr::from_ptr(value.cast()).to_bytes();
        if value.eq_ignore_ascii_case(b"password") || value.eq_ignore_ascii_case(b"password-text") {
            *(data as *mut bool)=true;
        }
    }
}

/// Fail closed unless source is a visible, focused editable non-password field
/// owned by the active Hyprland window's process. Source is borrowed from GI.
#[no_mangle]
pub unsafe extern "C" fn typeglow_atspi_eligible(source:*mut c_void, pid:u32) -> i32 {
    if source.is_null() || pid == 0 {return 0;}
    let states=ObjectRef(atspi_accessible_get_state_set(source));
    if states.0.is_null() || ![12,7,30,25].iter().all(|&state| atspi_state_set_contains(states.0,state) != 0) {return 0;}
    let mut err=ErrorRef(std::ptr::null_mut());
    let app=ObjectRef(atspi_accessible_get_application(source,&mut err.0));
    if !err.0.is_null() || app.0.is_null() {return 0;}
    let actual_pid=atspi_accessible_get_process_id(app.0,&mut err.0);
    if !err.0.is_null() || actual_pid != pid {return 0;}
    let mut node=source;
    let mut owned:Option<ObjectRef>=None;
    for _ in 0..32 {
        let role=atspi_accessible_get_role(node,&mut err.0);
        if !err.0.is_null() || role == 40 {return 0;}
        let attrs=atspi_accessible_get_attributes(node,&mut err.0);
        if !err.0.is_null() || attrs.is_null() {return 0;}
        let mut password=false;
        g_hash_table_foreach(attrs,check_password_attribute,(&mut password as *mut bool).cast());
        g_hash_table_unref(attrs);
        if password {return 0;}
        let parent=ObjectRef(atspi_accessible_get_parent(node,&mut err.0));
        if !err.0.is_null() {return 0;}
        if parent.0.is_null() {return 1;}
        let role=atspi_accessible_get_role(parent.0,&mut err.0);
        if !err.0.is_null() {return 0;}
        if role == 75 {return 1;}
        node=parent.0;
        owned=Some(parent);
    }
    drop(owned);
    0
}

/// Query and validate one glyph. Returns 1 valid, 0 no visible glyph, -1 unsafe.
#[no_mangle]
pub unsafe extern "C" fn typeglow_atspi_glyph(text:*mut c_void, offset:i32, coords:i32,
    dx:i32, dy:i32, field:Rect, result:*mut Rect) -> i32 {
    if text.is_null() || result.is_null() || offset < 0 || offset == i32::MAX {return -1;}
    let mut err=ErrorRef(std::ptr::null_mut());
    let count=atspi_text_get_character_count(text,&mut err.0);
    if !err.0.is_null() {return -1;}
    if offset >= count {return 0;}
    let char_ptr=atspi_text_get_text(text,offset,offset+1,&mut err.0);
    if !err.0.is_null() || char_ptr.is_null() {if !char_ptr.is_null() {g_free(char_ptr.cast());} return -1;}
    let empty=match CStr::from_ptr(char_ptr).to_str() {Ok(value)=>value.is_empty() || value.chars().all(char::is_whitespace), Err(_)=>true};
    g_free(char_ptr.cast());
    if empty {return 0;}
    let box_ptr=atspi_text_get_character_extents(text,offset,coords,&mut err.0);
    if !err.0.is_null() || box_ptr.is_null() {if !box_ptr.is_null() {g_boxed_free(atspi_rect_get_type(),box_ptr.cast());} return -1;}
    let rect=*box_ptr;
    g_boxed_free(atspi_rect_get_type(),box_ptr.cast());
    if rect.w == 0 || rect.h == 0 {return 0;}
    let (x,y,w,h)=(rect.x as i64,rect.y as i64,rect.w as i64,rect.h as i64);
    if w < 0 || h < 0 || w > 512 || h > 512 || x < field.x as i64-2 || y < field.y as i64-2 ||
        x+w > field.x as i64+field.w as i64+2 || y+h > field.y as i64+field.h as i64+2 {return -1;}
    let Some(cx)=rect.x.checked_add((rect.w-1).min(1.max(rect.w/4))) else {return -1;};
    let Some(cy)=rect.y.checked_add(rect.h/2) else {return -1;};
    let checked=atspi_text_get_offset_at_point(text,cx,cy,coords,&mut err.0);
    if !err.0.is_null() || checked != offset {return -1;}
    let (Some(x),Some(y))=(rect.x.checked_add(dx),rect.y.checked_add(dy)) else {return -1;};
    *result=Rect{x,y,..rect};
    1
}

#[repr(C)]
pub struct FieldContext {pub mode:i32,pub coords:i32,pub dx:i32,pub dy:i32,pub field:Rect,pub mapped:Rect}

unsafe fn component_rect(object:*mut c_void,coords:i32) -> Option<Rect> {
    let component=ObjectRef(atspi_accessible_get_component_iface(object));
    if component.0.is_null() {return None;}
    let mut err=ErrorRef(std::ptr::null_mut());
    let rect=atspi_component_get_extents(component.0,coords,&mut err.0);
    if !err.0.is_null() || rect.is_null() {
        if !rect.is_null(){g_boxed_free(atspi_rect_get_type(),rect.cast());}
        return None;
    }
    let value=*rect;
    g_boxed_free(atspi_rect_get_type(),rect.cast());
    Some(value)
}

#[no_mangle]
pub unsafe extern "C" fn typeglow_atspi_context(source:*mut c_void,window:Rect,xwayland:bool,out:*mut FieldContext) -> i32 {
    if source.is_null() || out.is_null() {return 0;}
    let mut err=ErrorRef(std::ptr::null_mut());
    let app=ObjectRef(atspi_accessible_get_application(source,&mut err.0));
    if !err.0.is_null() || app.0.is_null() {return 0;}
    let name=atspi_accessible_get_toolkit_name(app.0,&mut err.0);
    if !err.0.is_null() || name.is_null() {if !name.is_null(){g_free(name.cast());}return 0;}
    let chromium=CStr::from_ptr(name).to_bytes().eq_ignore_ascii_case(b"chromium");
    g_free(name.cast());
    let mut top=source;
    let mut owned:Option<ObjectRef>=None;
    let mut terminated=false;
    for _ in 0..32 {
        let parent=ObjectRef(atspi_accessible_get_parent(top,&mut err.0));
        if !err.0.is_null() {return 0;}
        if parent.0.is_null() {terminated=true;break;}
        let role=atspi_accessible_get_role(parent.0,&mut err.0);
        if !err.0.is_null() {return 0;}
        if role==75 {terminated=true;break;}
        top=parent.0;owned=Some(parent);
    }
    if !terminated {return 0;}
    let (Some(top_window),Some(top_screen))=(component_rect(top,1),component_rect(top,0)) else {return 0;};
    let mode=typeglow_coordinate_mode(top_window,top_screen,window,chromium,xwayland);
    if mode==0 {return 0;}
    let coords=if mode==1 {1} else {0};
    let (dx,dy)=if mode==2 {(0,0)} else {(window.x,window.y)};
    let Some(field)=component_rect(source,coords) else {return 0;};
    let (Some(mx),Some(my))=(field.x.checked_add(dx),field.y.checked_add(dy)) else {return 0;};
    let mapped=Rect{x:mx,y:my,..field};
    let (x,y,w,h)=(mx as i64,my as i64,mapped.w as i64,mapped.h as i64);
    if w<=0 || h<=0 || x<window.x as i64-4 || y<window.y as i64-4 ||
        x+w>window.x as i64+window.w as i64+4 || y+h>window.y as i64+window.h as i64+4 {return 0;}
    *out=FieldContext{mode,coords,dx,dy,field,mapped};
    drop(owned);
    1
}

#[repr(C)]
pub struct CaptureBuffer { pub data: *mut u8, pub len: usize }

struct CaptureGuard(CaptureBuffer);
impl Drop for CaptureGuard {
    fn drop(&mut self) { unsafe {typeglow_capture_free(self.0.data,self.0.len)} }
}

fn ppm_token<'a>(data: &'a [u8], cursor: &mut usize) -> Option<&'a [u8]> {
    loop {
        while data.get(*cursor).is_some_and(u8::is_ascii_whitespace) {*cursor += 1;}
        if data.get(*cursor) != Some(&b'#') {break;}
        while let Some(&ch) = data.get(*cursor) {*cursor+=1; if ch == b'\n' {break;}}
    }
    let start=*cursor;
    while data.get(*cursor).is_some_and(|ch| !ch.is_ascii_whitespace() && *ch != b'#') {*cursor+=1;}
    if start == *cursor {None} else {Some(&data[start..*cursor])}
}

fn parse_ppm(data:&[u8], width:usize, height:usize) -> Option<&[u8]> {
    let mut pos=0;
    if ppm_token(data,&mut pos)? != b"P6" {return None;}
    for expected in [width,height,255] {
        if std::str::from_utf8(ppm_token(data,&mut pos)?).ok()?.parse::<usize>().ok()? != expected {return None;}
    }
    if !data.get(pos)?.is_ascii_whitespace() {return None;}
    let cr=data[pos]==b'\r'; pos+=1;
    if cr && data.get(pos)==Some(&b'\n') {pos+=1;}
    let pixels=data.get(pos..)?;
    if pixels.len() != width.checked_mul(height)?.checked_mul(3)? {return None;}
    Some(pixels)
}

/// Capture one bounded region and return only encoded glyph masks, as JSON.
#[no_mangle]
pub unsafe extern "C" fn typeglow_capture_masks(identifier:*const c_char, x:i32, y:i32,
    width:u32, height:u32, boxes:*const Rect, count:usize, result:*mut CaptureBuffer) -> i32 {
    if result.is_null() || boxes.is_null() || count == 0 || count > 256 {return 0;}
    (*result).data=std::ptr::null_mut(); (*result).len=0;
    let boxes=std::slice::from_raw_parts(boxes,count);
    for r in boxes {
        if r.x < 0 || r.y < 0 || r.w <= 0 || r.h <= 0 || r.w > 512 || r.h > 512 ||
            (r.x as i64+r.w as i64) > width as i64 || (r.y as i64+r.h as i64) > height as i64 {return 0;}
    }
    let mut capture=CaptureGuard(CaptureBuffer{data:std::ptr::null_mut(),len:0});
    if typeglow_capture(identifier,x,y,width,height,&mut capture.0) == 0 {return 0;}
    let data=std::slice::from_raw_parts(capture.0.data,capture.0.len);
    let Some(frame)=parse_ppm(data,width as usize,height as usize) else {return 0;};
    let mut json=String::from("[");
    for (index,r) in boxes.iter().enumerate() {
        if index != 0 {json.push(',');}
        let (w,h)=(r.w as usize,r.h as usize);
        let mut input=vec![255u8;w*h*4];
        for row in 0..h {for col in 0..w {
            let src=((r.y as usize+row)*width as usize+r.x as usize+col)*3;
            let dst=(row*w+col)*4;
            input[dst..dst+3].copy_from_slice(&frame[src..src+3]);
        }}
        let mut mask=vec![0u8;w*h*4];
        let valid=typeglow_mask(input.as_ptr(),mask.as_mut_ptr(),w as u32,h as u32) != 0;
        input.fill(0);
        if !valid {json.push_str("null"); continue;}
        let mut png=Vec::new();
        {
            let mut encoder=png::Encoder::new(&mut png,w as u32,h as u32);
            encoder.set_color(png::ColorType::Rgba);
            encoder.set_depth(png::BitDepth::Eight);
            let Ok(mut writer)=encoder.write_header() else {return 0;};
            if writer.write_image_data(&mask).is_err() {return 0;}
        }
        json.push_str("\"data:image/png;base64,");
        STANDARD.encode_string(&png,&mut json);
        json.push('"');
    }
    json.push(']');
    let mut data=json.into_bytes().into_boxed_slice();
    (*result).len=data.len(); (*result).data=data.as_mut_ptr(); std::mem::forget(data);
    1
}

/// Read one Hyprland IPC response; returned bytes are freed by capture_free.
#[no_mangle]
pub unsafe extern "C" fn typeglow_hypr_query(path: *const c_char, query: *const c_char,
    result: *mut CaptureBuffer) -> i32 {
    if path.is_null() || query.is_null() || result.is_null() { return 0; }
    (*result).data = std::ptr::null_mut();
    (*result).len = 0;
    let Ok(path) = CStr::from_ptr(path).to_str() else { return 0; };
    let Ok(query) = CStr::from_ptr(query).to_str() else { return 0; };
    if query != "activewindow" && query != "monitors" { return 0; }
    let Ok(mut stream) = UnixStream::connect(path) else { return 0; };
    if stream.set_read_timeout(Some(Duration::from_millis(150))).is_err()
        || stream.set_write_timeout(Some(Duration::from_millis(150))).is_err()
        || stream.write_all(format!("j/{query}").as_bytes()).is_err() { return 0; }
    let mut data = Vec::new();
    const LIMIT: usize = 1_048_576;
    if stream.take((LIMIT+1) as u64).read_to_end(&mut data).is_err()
        || data.is_empty() || data.len() > LIMIT { return 0; }
    let mut data = data.into_boxed_slice();
    (*result).len = data.len();
    (*result).data = data.as_mut_ptr();
    std::mem::forget(data);
    1
}

/// Capture only the requested toplevel rectangle. The caller owns the result
/// and must release it with typeglow_capture_free. Never writes image files.
#[no_mangle]
pub unsafe extern "C" fn typeglow_capture(identifier: *const c_char, x:i32, y:i32,
    width:u32, height:u32, result:*mut CaptureBuffer) -> i32 {
    if identifier.is_null() || result.is_null() || x < 0 || y < 0 || width == 0 || height == 0
        || (width as u64)*(height as u64) > 4_000_000 { return 0; }
    (*result).data = std::ptr::null_mut();
    (*result).len = 0;
    let Ok(id) = CStr::from_ptr(identifier).to_str() else {return 0;};
    if id.is_empty() {return 0;}
    let region = format!("{x},{y} {width}x{height}");
    let Ok(mut child) = Command::new("grim")
        .args(["-t", "ppm", "-s", "1", "-T", id, "-g", &region, "-"])
        .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn()
        else {return 0;};
    let Some(stdout) = child.stdout.take() else {let _ = child.kill(); let _ = child.wait(); return 0;};
    let limit = (width as u64)*(height as u64)*3+4096;
    let (tx,rx) = mpsc::sync_channel(1);
    std::thread::spawn(move || {
        let mut data = Vec::new();
        let ok = stdout.take(limit+1).read_to_end(&mut data).is_ok() && data.len() as u64 <= limit;
        let _ = tx.send(if ok {Some(data)} else {None});
    });
    let deadline = Instant::now()+Duration::from_millis(450);
    let success = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status.success(),
            Ok(None) if Instant::now() < deadline => std::thread::sleep(Duration::from_millis(1)),
            _ => {let _ = child.kill(); let _ = child.wait(); break false;}
        }
    };
    if !success {return 0;}
    let Ok(Some(data)) = rx.recv_timeout(deadline.saturating_duration_since(Instant::now())) else {return 0;};
    if data.is_empty() {return 0;}
    let mut data = data.into_boxed_slice();
    (*result).len = data.len();
    (*result).data = data.as_mut_ptr();
    std::mem::forget(data);
    1
}

#[no_mangle]
pub unsafe extern "C" fn typeglow_capture_free(data:*mut u8, len:usize) {
    if !data.is_null() && len > 0 {
        let mut data = Box::from_raw(std::ptr::slice_from_raw_parts_mut(data, len));
        data.fill(0);
    }
}

#[repr(C)]
#[derive(Copy, Clone, PartialEq, Eq)]
pub struct Rect { pub x:i32, pub y:i32, pub w:i32, pub h:i32 }

/// 0: unsafe to map, 1: window coordinates, 2: screen, 3: screen-local.
#[no_mangle]
pub extern "C" fn typeglow_coordinate_mode(top_window: Rect, top_screen: Rect,
    window: Rect, prefer_screen: bool, xwayland: bool) -> i32 {
    let close = |a:i32,b:i32,t:i64| (a as i64-b as i64).abs() <= t;
    let size_ok = |r:Rect| close(r.w,window.w,3) && close(r.h,window.h,3);
    if !prefer_screen && size_ok(top_window) && close(top_window.x,0,1) && close(top_window.y,0,1) {
        return 1;
    }
    if size_ok(top_screen) && close(top_screen.x,window.x,2) && close(top_screen.y,window.y,2) {
        return 2;
    }
    if !xwayland && size_ok(top_screen) && close(top_screen.x,0,1) && close(top_screen.y,0,1) {
        return 3;
    }
    0
}

/// Return -1 for a removed record and the updated offset otherwise.
#[no_mangle]
pub extern "C" fn typeglow_edit_offset(offset:i64, start:i64, count:i64, insert:bool) -> i64 {
    if offset < 0 || start < 0 || count <= 0 { return -2; }
    let Some(end) = start.checked_add(count) else {return -2;};
    if !insert && offset >= start && offset < end {return -1;}
    if offset >= start {
        return if insert {offset.checked_add(count)} else {offset.checked_sub(count)}.unwrap_or(-2);
    }
    offset
}

#[repr(C)]
pub struct EditRecord {
    pub offset: i64,
    pub same_source: u8,
    pub dirty: u8,
    pub removed: u8,
}

#[repr(C)]
pub struct TimelineEntry {pub id:u64, pub born:f64}
pub struct Timeline {born:HashMap<u64,f64>}

#[no_mangle]
pub extern "C" fn typeglow_timeline_new() -> *mut Timeline {
    Box::into_raw(Box::new(Timeline{born:HashMap::new()}))
}
#[no_mangle]
pub unsafe extern "C" fn typeglow_timeline_clear(state:*mut Timeline) {
    if let Some(state)=state.as_mut() {state.born.clear();}
}
#[no_mangle]
pub unsafe extern "C" fn typeglow_timeline_free(state:*mut Timeline) {
    if !state.is_null() {drop(Box::from_raw(state));}
}
/// Synchronize live IDs and identify unexpired animations. No text is stored.
#[no_mangle]
pub unsafe extern "C" fn typeglow_timeline_filter(state:*mut Timeline, entries:*const TimelineEntry,
    len:usize, now:f64, duration:f64, alive:*mut u8) -> i32 {
    if state.is_null() || len > 256 || !now.is_finite() || !duration.is_finite() || duration <= 0.0
        || (len > 0 && (entries.is_null() || alive.is_null())) {return 0;}
    let entries=if len == 0 {&[]} else {std::slice::from_raw_parts(entries,len)};
    if entries.iter().any(|entry| !entry.born.is_finite()) {return 0;}
    let ids:HashSet<u64>=entries.iter().map(|entry| entry.id).collect();
    if ids.len() != len {return 0;}
    let state=&mut *state;
    state.born.retain(|id,_| ids.contains(id));
    for (index,entry) in entries.iter().enumerate() {
        let born=*state.born.entry(entry.id).or_insert(entry.born);
        *alive.add(index)=u8::from(now-born < duration);
    }
    state.born.retain(|_,born| now-*born < duration);
    1
}

/// Update short-lived animation records for one AT-SPI edit; no text is passed.
#[no_mangle]
pub unsafe extern "C" fn typeglow_apply_edit(records: *mut EditRecord, len: usize,
    start: i64, count: i64, insert: bool, rich: bool) -> i32 {
    if len > 256 || (len > 0 && records.is_null()) || start < 0 || count <= 0
        || start.checked_add(count).is_none() { return 0; }
    let records = if len == 0 { &mut [] } else { std::slice::from_raw_parts_mut(records,len) };
    // Validate first, so failure never leaves records partially modified.
    if records.iter().any(|r| r.offset < 0 ||
        (r.same_source != 0 && typeglow_edit_offset(r.offset,start,count,insert) == -2)) {return 0;}
    for r in records {
        if r.same_source != 0 {
            if r.offset >= start.saturating_sub(2) {r.dirty = 1;}
            let updated = typeglow_edit_offset(r.offset,start,count,insert);
            if updated == -1 {r.removed = 1;} else {r.offset = updated;}
        } else if rich {r.dirty = 1;}
    }
    1
}

/// Input and output contain width*height tightly packed RGBA pixels.
/// Returns 1 for a usable mask, 0 if the image is not a glyph.
#[no_mangle]
pub unsafe extern "C" fn typeglow_mask(input: *const u8, output: *mut u8, width: u32, height: u32) -> i32 {
    let (w, h) = (width as usize, height as usize);
    if input.is_null() || output.is_null() || w == 0 || h == 0 || w > 512 || h > 512 {
        return 0;
    }
    let pixels = std::slice::from_raw_parts(input, w * h * 4);
    let out = std::slice::from_raw_parts_mut(output, w * h * 4);
    let luma = |x: usize, y: usize| -> f64 {
        let p = (y*w+x)*4;
        (pixels[p] as u32*54 + pixels[p+1] as u32*183 + pixels[p+2] as u32*19) as f64 / 256.0
    };
    let mut border = Vec::with_capacity(2*(w+h));
    for x in 0..w { border.push(luma(x,0)); }
    for x in 0..w { border.push(luma(x,h-1)); }
    for y in 0..h { border.push(luma(0,y)); }
    for y in 0..h { border.push(luma(w-1,y)); }
    border.sort_unstable_by(|a,b| a.total_cmp(b));
    let bg = (border[border.len()/2-1] + border[border.len()/2])/2.0;
    let dark = bg < 128.0;
    let contrast = if dark { 255.0-bg } else { bg }.max(64.0);
    let table: Vec<u8> = (0..256).map(|v| {
        let d = if dark {v as f64-bg} else {bg-v as f64};
        (((d/contrast-0.16)/0.72).clamp(0.0,1.0)*255.0).round_ties_even() as u8
    }).collect();
    out.fill(255);
    for y in 0..h { for x in 0..w {
        let p = (y*w+x)*4;
        let rgb = &pixels[p..p+3];
        let low = *rgb.iter().min().unwrap() as f64;
        let high = *rgb.iter().max().unwrap() as f64;
        out[p+3] = if dark && (low < 100.0 || high-low > 28.0_f64.max(high*0.24)) { 0 }
                   else { table[luma(x,y) as usize] };
    }}
    if w >= 4 && h >= 8 {
        let mut runs = vec![0;w];
        for x in 0..w {
            let mut run = 0;
            for y in 0..h {
                run = if out[(y*w+x)*4+3] > 80 {run+1} else {0};
                runs[x] = runs[x].max(run);
            }
        }
        let edge = w.saturating_sub(4);
        let inner = runs[..edge].iter().copied().max().unwrap_or(0);
        let candidates: Vec<usize> = (edge..w).filter(|&x| runs[x] as f64 >= h as f64*0.86 ||
            (runs[x] as f64 >= h as f64*0.68 && runs[x] >= inner+3)).collect();
        let outside = (0..h).flat_map(|y| (0..w).map(move |x| (x,y)))
            .filter(|&(x,y)| !candidates.contains(&x) && out[(y*w+x)*4+3] > 80).count();
        if outside >= 3.max(h/8) {
            for x in candidates { for y in 0..h {out[(y*w+x)*4+3] = 0;} }
        }
    }
    if w >= 4 && h >= 6 && w*h <= 16384 {
        let mut seen = vec![false;w*h];
        let mut components: Vec<(usize,usize,Vec<usize>)> = Vec::new();
        for i in 0..w*h {
            if seen[i] || out[i*4+3] <= 50 {continue;}
            seen[i] = true;
            let mut q = VecDeque::from([i]);
            let mut component = Vec::new();
            let (mut left,mut right) = (i%w,i%w);
            while let Some(p) = q.pop_front() {
                let (x,y) = (p%w,p/w);
                left=left.min(x); right=right.max(x); component.push(p);
                for ny in y.saturating_sub(1)..=(y+1).min(h-1) {
                    for nx in x.saturating_sub(1)..=(x+1).min(w-1) {
                        let n=ny*w+nx;
                        if !seen[n] && out[n*4+3] > 50 {seen[n]=true; q.push_back(n);}
                    }
                }
            }
            components.push((left,right,component));
        }
        let edge_width = 4.max((w*3+9)/10);
        let largest = components.iter().filter(|(l,r,p)| r-l+1 > edge_width && p.len()>=6)
            .map(|(_,_,p)| p.len()).max();
        if let Some(largest) = largest {
            for (left,right,pixels) in components {
                if (left==0 || right==w-1) && right-left+1<=edge_width && pixels.len()<=largest {
                    for p in pixels {out[p*4+3]=0;}
                }
            }
        }
    }
    let count = out.chunks_exact(4).filter(|p| p[3] > 80).count();
    let fraction = count as f64/(w*h) as f64;
    if (0.015..=0.68).contains(&fraction) {1} else {0}
}
