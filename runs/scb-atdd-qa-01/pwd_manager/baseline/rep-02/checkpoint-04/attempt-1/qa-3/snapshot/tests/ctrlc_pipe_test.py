import os, sys, time, tempfile, subprocess, signal
PROG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pwd_manager.py")
fake = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
clip = os.path.join(fake, "clip.txt")
for name, body in [("pbcopy", 'cat > "%s"' % clip), ("pbpaste", 'cat "%s"' % clip)]:
    p = os.path.join(fake, name); open(p, "w").write("#!/bin/sh\n%s\n" % body); os.chmod(p, 0o755)
home = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
env = dict(os.environ, HOME=home, PATH=fake+":"+os.environ["PATH"])
subprocess.run([sys.executable,PROG],input="masterkey1\nmasterkey1\nmasterkey1\na\nsite\n\nbob\nhunter2\n\n\nq\n",env=env,capture_output=True,text=True)
for delay in (0.0, 0.05, 0.3):
    open(clip,"w").write("")
    pr = subprocess.Popen([sys.executable,PROG]+sys.argv[1:],stdin=subprocess.PIPE,stdout=subprocess.PIPE,env=env,text=True,start_new_session=True)
    pr.stdin.write("masterkey1\ns\nsite\np\n"); pr.stdin.flush()
    end=time.time()+10
    while open(clip).read()!="hunter2" and time.time()<end: time.sleep(0.01)
    time.sleep(delay)
    open(clip,"w").write("changed-by-other-app")
    os.killpg(pr.pid, signal.SIGINT); time.sleep(1)
    print(delay, "after ctrl-c:", repr(open(clip).read()))
    try:
        pr.stdin.write("q\n"); pr.stdin.close()
    except BrokenPipeError: pass
    out=pr.stdout.read(); pr.wait()
    time.sleep(0.5); print("final:", repr(open(clip).read())); print(out[-300:])
