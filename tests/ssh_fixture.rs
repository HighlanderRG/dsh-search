// Disposable local SSH stand-in. Never connects, never runs the bundle or calls sudo.
use std::{
    env,
    process::{Command, Stdio},
};
fn main() {
    let args: Vec<_> = env::args().skip(1).collect();
    assert!(args.contains(&"fixture@invalid.example".to_string()));
    let remote = args.last().unwrap();
    if remote.starts_with("sudo -n /usr/bin/python3 -I -c '") {
        let (script, tail) = remote
            .split_once('\'')
            .unwrap()
            .1
            .rsplit_once('\'')
            .unwrap();
        let code = script.replace(
            r#"subprocess.call(["/usr/bin/python3","-I",name,sys.argv[2]])"#,
            r#"0 if __import__("zipfile").is_zipfile(name) else 1"#,
        );
        assert!(!code.contains("subprocess.call"));
        let status = Command::new("python")
            .args(["-I", "-c", &code])
            .args(tail.split_whitespace())
            .stdin(Stdio::inherit())
            .status()
            .unwrap();
        assert!(status.success());
    } else if remote == "sudo -n /usr/bin/cat /etc/dsh-search/token" {
        assert!(
            Command::new("python")
                .args(["-I", "-c", "import secrets;print(secrets.token_hex(32))"])
                .status()
                .unwrap()
                .success()
        );
    } else {
        assert!(args.contains(&"127.0.0.1:18763:127.0.0.1:18763".to_string()));
        assert!(args.contains(&"-N".to_string()));
    }
}
