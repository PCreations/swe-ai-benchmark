# Change the clipboard as soon as it holds the value, then Ctrl-C at various delays.
import os, sys, time, tempfile, subprocess, signal
PROG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pwd_manager.py")
fake = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
clip = os.path.join(fake, "clip.txt"); open(clip, "w").write("")
home = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
for name, b in [("pbcopy", 'cat > "%s"' % clip), ("pbpaste", 'cat "%s"' % clip)]:
    p = os.path.join(fake, name); open(p, "w").write("#!/bin/sh\n%s\n" % b); os.chmod(p, 0o755)
env = dict(os.environ, HOME=home, PATH=fake+":"+os.environ["PATH"])
subprocess.run([sys.executable,PROG],input="masterkey1\nmasterkey1\nmasterkey1\na\nsite\n\nbob\nhunter2\n\n\nq\n",env=env,capture_output=True,text=True)
mode = sys.argv[1] if len(sys.argv) > 1 else "poll"
for delay in [0, 0.01, 0.05, 0.1, 0.2, 0.5]:
    open(clip,"w").write("")
    pr = subprocess.Popen([sys.executable,PROG],stdin=subprocess.PIPE,stdout=subprocess.PIPE,env=env,text=True,start_new_session=True)
    pr.stdin.write("masterkey1\ns\nsite\np\n"); pr.stdin.flush()
    end = time.time()+10
    while time.time()<end and open(clip).read()!="hunter2": time.sleep(0.001)
    open(clip,"w").write("changed-by-other-app")
    time.sleep(delay)
    os.kill(pr.pid, signal.SIGINT); time.sleep(1.5)
    r = open(clip).read()
    pr.stdin.write("q\n"); pr.stdin.close(); out = pr.stdout.read(); pr.wait()
    print(delay, repr(r), "OK" if r=="changed-by-other-app" else "FAIL\n"+out[-400:])
