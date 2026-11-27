use std::{env,fs,io,os::unix::{fs::{OpenOptionsExt,PermissionsExt},process::CommandExt},path::{Path,PathBuf},process::{Command,Stdio},sync::atomic::{AtomicBool,Ordering},thread,time::Duration};
mod kitty;

static STOP:AtomicBool=AtomicBool::new(false);
extern "C" fn signal_stop(_:libc::c_int) {STOP.store(true,Ordering::SeqCst);}

struct Control {root:PathBuf,runtime:PathBuf,state:PathBuf,exe:PathBuf}
struct Lock(fs::File);
impl Lock {
    fn acquire(path:&Path,nonblocking:bool) -> io::Result<Self> {
        let file=fs::OpenOptions::new().create(true).write(true).mode(0o600).open(path)?;
        let flags=libc::LOCK_EX | if nonblocking {libc::LOCK_NB} else {0};
        if unsafe {libc::flock(std::os::fd::AsRawFd::as_raw_fd(&file),flags)} != 0 {return Err(io::Error::last_os_error());}
        Ok(Self(file))
    }
}
impl Drop for Lock {fn drop(&mut self){unsafe {libc::flock(std::os::fd::AsRawFd::as_raw_fd(&self.0),libc::LOCK_UN);}}}

fn detached(command:&mut Command) -> &mut Command {
    unsafe {command.pre_exec(|| if libc::setsid() < 0 {Err(io::Error::last_os_error())} else {Ok(())})};
    command
}
impl Control {
    fn new() -> io::Result<Self> {
        let root=PathBuf::from(env::var_os("TYPEGLOW_SERVICE_ROOT").ok_or_else(|| io::Error::other("missing service root"))?).canonicalize()?;
        let home=PathBuf::from(env::var_os("HOME").ok_or_else(|| io::Error::other("missing HOME"))?);
        let runtime=PathBuf::from(env::var_os("XDG_RUNTIME_DIR").unwrap_or_else(|| format!("/run/user/{}",unsafe{libc::getuid()}).into())).join("typeglow");
        fs::create_dir_all(&runtime)?;
        fs::set_permissions(&runtime,fs::Permissions::from_mode(0o700))?;
        let state=PathBuf::from(env::var_os("XDG_STATE_HOME").unwrap_or_else(|| home.join(".local/state").into_os_string())).join("typeglow/enabled");
        Ok(Self{root,runtime,state,exe:env::current_exe()?.canonicalize()?})
    }
    fn pid_path(&self) -> PathBuf {self.runtime.join("pid")}
    fn running(&self) -> Option<i32> {
        let pid:i32=fs::read_to_string(self.pid_path()).ok()?.trim().parse().ok()?;
        if pid <= 0 || fs::read_link(format!("/proc/{pid}/exe")).ok()? != self.exe {return None;}
        let cmd=fs::read(format!("/proc/{pid}/cmdline")).ok()?;
        if !cmd.split(|b| *b==0).any(|part| part==b"run") {return None;}
        let environment=fs::read(format!("/proc/{pid}/environ")).ok()?;
        let marker=format!("TYPEGLOW_SERVICE_ROOT={}",self.root.display());
        if !environment.split(|b| *b==0).any(|part| part==marker.as_bytes()) {return None;}
        Some(pid)
    }
    fn ipc(&self) -> io::Result<std::process::Output> {
        Command::new("quickshell").args(["ipc","-p"]).arg(&self.root).args(["call","typeglow","status"]).stderr(Stdio::null()).output()
    }
    fn status(&self) -> i32 {
        if self.running().is_none() {println!("Typeglow stopped");return 1;}
        match self.ipc() {
            Ok(out) if out.status.success() => {use std::io::Write;let _=io::stdout().write_all(&out.stdout);0},
            _ => 1,
        }
    }
    fn enabled(&self,on:bool) -> bool {
        let Some(parent)=self.state.parent() else {return false;};
        if fs::create_dir_all(parent).is_err() {return false;}
        let tmp=parent.join(format!("enabled.{}.tmp",std::process::id()));
        if fs::write(&tmp,if on {"on\n"} else {"off\n"}).is_err() || fs::rename(&tmp,&self.state).is_err() {let _=fs::remove_file(tmp);return false;}
        if !self.root.join("integrations/kitty/typeglow.pipeline").is_file() {return true;}
        let success=kitty::apply(self,if on {"on"} else {"off"},true).is_ok();
        if !success {eprintln!("Typeglow: Kitty state could not be synchronized");}
        success
    }
    fn valid_config(&self) -> bool {
        let path=env::var_os("TYPEGLOW_CONFIG").map(PathBuf::from).unwrap_or_else(||self.root.join("config.json"));
        let Ok(bytes)=fs::read(path) else {return false;};
        let Ok(value)=serde_json::from_slice::<serde_json::Value>(&bytes) else {return false;};
        for (key,low,high) in [("duration",100.,5000.),("intensity",0.,1.),("radius",1.,64.),("max_glows",1.,256.),("settle_ms",1.,100.)] {
            if !value.get(key).and_then(|v|v.as_f64()).is_some_and(|n|n.is_finite() && n>=low && n<=high) {return false;}
        }
        let color=value.get("color").and_then(|v|v.as_str()).unwrap_or("").as_bytes();
        if color.len()!=7 || color[0]!=b'#' || !color[1..].iter().all(u8::is_ascii_hexdigit) {return false;}
        value.get("include_classes").and_then(|v|v.as_array()).is_some_and(|a|a.iter().all(|v|v.is_string()))
    }
    fn run(&self) -> i32 {
        let _lock=match Lock::acquire(&self.runtime.join("lock"),true) {Ok(lock)=>lock,Err(_)=>{println!("Typeglow already running");return 0;}};
        if env::var_os("HYPRLAND_INSTANCE_SIGNATURE").is_none() || env::var_os("WAYLAND_DISPLAY").is_none() {eprintln!("Start inside the Hyprland Wayland session");return 1;}
        if !self.valid_config() {eprintln!("Check config.json");return 1;}
        let mut cmd=Command::new("quickshell");
        cmd.args(["--no-duplicate","-p"]).arg(&self.root);
        let mut child=match detached(&mut cmd).spawn() {Ok(c)=>c,Err(_)=>{eprintln!("Missing quickshell");return 1;}};
        if fs::write(self.pid_path(),format!("{}\n",std::process::id())).is_err() {unsafe{libc::kill(-(child.id() as i32),libc::SIGTERM)};let _=child.wait();return 1;}
        unsafe {libc::signal(libc::SIGTERM,signal_stop as *const () as libc::sighandler_t);libc::signal(libc::SIGINT,signal_stop as *const () as libc::sighandler_t);}
        let code=loop {
            if STOP.load(Ordering::SeqCst) {unsafe{libc::kill(-(child.id() as i32),libc::SIGTERM)};break child.wait().ok().and_then(|s|s.code()).unwrap_or(0);}
            match child.try_wait() {Ok(Some(status))=>break status.code().unwrap_or(1),Ok(None)=>thread::sleep(Duration::from_millis(30)),Err(_)=>break 1}
        };
        unsafe {libc::kill(-(child.id() as i32),libc::SIGTERM)};
        let _=fs::remove_file(self.pid_path());
        code
    }
    fn stop(&self) -> i32 {
        if let Some(pid)=self.running() {
            unsafe {libc::kill(pid,libc::SIGTERM)};
            for _ in 0..80 {if self.running().is_none(){break;} thread::sleep(Duration::from_millis(50));}
        }
        let running=self.running().is_some();
        let synced=!running && self.enabled(false);
        println!("{}",if running {"Typeglow still stopping"} else {"Typeglow stopped"});
        i32::from(running || !synced)
    }
    fn start(&self) -> i32 {
        if self.running().is_some() {return if self.enabled(true) {self.status()} else {1};}
        let mut command=Command::new(&self.exe);
        command.arg("run").stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
        let mut child=match detached(&mut command).spawn(){Ok(c)=>c,Err(_)=>{eprintln!("Typeglow failed to start");return 1;}};
        for _ in 0..80 {
            if child.try_wait().ok().flatten().is_some(){eprintln!("Typeglow failed; use ./typeglow run for diagnostics");return 1;}
            if self.running().is_some() {
                if let Ok(output)=self.ipc() {
                    if output.status.success() && serde_json::from_slice::<serde_json::Value>(&output.stdout).ok().and_then(|v|v.get("backendRunning").and_then(|b|b.as_bool()))==Some(true) {
                        if !self.enabled(true) {return 1;}
                        println!("Typeglow started");return 0;
                    }
                }
            }
            thread::sleep(Duration::from_millis(50));
        }
        if let Some(pid)=self.running(){unsafe{libc::kill(pid,libc::SIGTERM)};}
        eprintln!("Typeglow startup timed out; use ./typeglow run");1
    }
}
fn main() {
    let control=match Control::new(){Ok(c)=>c,Err(_)=>{eprintln!("Typeglow: cannot initialize controller");std::process::exit(1)}};
    let command=env::args().nth(1).unwrap_or_else(||"help".into());
    let _control_lock=if ["start","stop","restore"].contains(&command.as_str()) {
        match Lock::acquire(&control.runtime.join("control.lock"),false){Ok(lock)=>Some(lock),Err(_)=>{eprintln!("Typeglow: control lock unavailable");std::process::exit(1)}}
    } else {None};
    let code=match command.as_str(){
        "run"=>control.run(),"start"=>control.start(),"stop"=>control.stop(),"status"=>control.status(),
        "restore"=>if fs::read_to_string(&control.state).ok().is_some_and(|s|s.trim()=="on"){control.start()}else{0},
        "kitty-prepare"=>if kitty::apply(&control,"prepare",false).is_ok(){0}else{eprintln!("Typeglow: Kitty preparation failed");1},
        _=>{println!("Usage: ./typeglow {{run|start|stop|status|restore}}");i32::from(command!="help")}
    };
    std::process::exit(code);
}
