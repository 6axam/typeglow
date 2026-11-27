use std::{ffi::OsString, fs, io, os::unix::{ffi::OsStrExt,fs::{MetadataExt,OpenOptionsExt}},path::{Path,PathBuf}, sync::atomic::{AtomicU64,Ordering}};
use super::{Control,Lock};
static SERIAL:AtomicU64=AtomicU64::new(0);

fn write_if_changed(path:&Path,content:&[u8]) -> io::Result<bool> {
    if fs::read(path).ok().as_deref()==Some(content) {return Ok(false);}
    let parent=path.parent().ok_or_else(||io::Error::other("invalid path"))?;
    let tmp=parent.join(format!(".typeglow-{}-{}",std::process::id(),SERIAL.fetch_add(1,Ordering::Relaxed)));
    let result=(|| {use std::io::Write;let mut file=fs::OpenOptions::new().write(true).create_new(true).mode(0o600).open(&tmp)?;
        file.write_all(content)?;drop(file);fs::rename(&tmp,path)?;Ok(true)})();
    if result.is_err(){let _=fs::remove_file(&tmp);} result
}
fn managed(pid:i32,required:&[u8]) -> bool {
    let path=PathBuf::from(format!("/proc/{pid}"));
    if !path.metadata().is_ok_and(|m|m.uid()==unsafe{libc::getuid()}) {return false;}
    if !fs::read_link(path.join("exe")).is_ok_and(|p|p==Path::new("/usr/bin/kitty")) {return false;}
    fs::read(path.join("cmdline")).is_ok_and(|cmd|cmd.split(|b|*b==0).any(|part|part==required))
}
fn reload(pipeline:&Path) -> usize {
    let mut required=OsString::from("custom_shaders=");required.push(pipeline);
    let required=required.as_os_str().as_bytes();
    let mut count=0;
    if let Ok(entries)=fs::read_dir("/proc") {for entry in entries.flatten() {
        let Some(pid)=entry.file_name().to_str().and_then(|s|s.parse::<i32>().ok()).filter(|p|*p>0) else {continue};
        if !managed(pid,required){continue;}
        let fd=unsafe {libc::syscall(libc::SYS_pidfd_open,pid,0) as i32};
        if fd >= 0 {
            if managed(pid,required) && unsafe{libc::syscall(libc::SYS_pidfd_send_signal,fd,libc::SIGUSR1,std::ptr::null::<libc::siginfo_t>(),0)}==0 {count+=1;}
            unsafe{libc::close(fd)};
        } else if io::Error::last_os_error().raw_os_error()==Some(libc::ENOSYS) && managed(pid,required)
            && unsafe{libc::kill(pid,libc::SIGUSR1)}==0 {count+=1;}
    }} count
}
pub fn apply(control:&Control, action:&str, quiet:bool) -> io::Result<()> {
    let source=control.root.join("integrations/kitty");
    let runtime=control.runtime.join("kitty");
    fs::create_dir_all(&runtime)?;
    let _lock=Lock::acquire(&runtime.join("lock"),false)?;
    let enabled=match action {"on"=>true,"off"=>false,"prepare"=>fs::read_to_string(&control.state).ok().is_some_and(|s|s.trim().eq_ignore_ascii_case("on")),_=>return Err(io::Error::other("invalid action"))};
    let mut changed=false;
    for entry in fs::read_dir(&source)? {
        let entry=entry?;
        if entry.path().extension().is_some_and(|ext|ext=="slang") {
            changed|=write_if_changed(&runtime.join(entry.file_name()),&fs::read(entry.path())?)?;
        }
    }
    let pipeline=runtime.join("typeglow.pipeline");
    let mut data=format!("var bool TYPEGLOW_ENABLED {}\n",if enabled {"true"} else {"false"}).into_bytes();
    data.extend(fs::read(source.join("typeglow.pipeline"))?);
    changed|=write_if_changed(&pipeline,&data)?;
    let count=if changed {reload(&pipeline)} else {0};
    if !quiet {
        if action=="prepare" {println!("{}",pipeline.display());}
        else {println!("Kitty {}; reloaded {} managed window process(es)",if enabled {"on"} else {"off"},count);}
    }
    Ok(())
}
