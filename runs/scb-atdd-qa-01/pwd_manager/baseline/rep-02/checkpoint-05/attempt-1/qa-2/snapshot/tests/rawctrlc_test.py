# Ctrl-C delivered as a literal \x03 byte (no signal generation).
import os, sys, time, tempfile, subprocess
PROG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pwd_manager.py")
fake = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
clip = os.path.join(fake, "clip.txt"); open(clip, "w").write("")
for name, body in [("pbcopy", 'cat > "%s"' % clip), ("pbpaste", 'cat "%s"' % clip)]:
    p = os.path.join(fake, name); open(p, "w").write("#!/bin/sh\n%s\n" % body); os.chmod(p, 0o755)
home = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
env = dict(os.environ, HOME=home, PATH=fake+":"+os.environ["PATH"])
subprocess.run([sys.executable,PROG],input="masterkey1\nmasterkey1\nmasterkey1\na\nsite\n\nbob\nhunter2\n\n\nq\n",env=env,capture_output=True,text=True)
for changed in (True, False):
    pr = subprocess.Popen([sys.executable,PROG],stdin=subprocess.PIPE,stdout=subprocess.PIPE,env=env,text=True)
    pr.stdin.write("masterkey1\ns\nsite\np\n"); pr.stdin.flush()
    end=time.time()+10
    while open(clip).read()!="hunter2" and time.time()<end: time.sleep(0.01)
    if changed: open(clip,"w").write("changed-by-other-app")
    pr.stdin.write("\x03"); pr.stdin.flush(); time.sleep(1)
    print("changed=%s after ctrl-c: %r" % (changed, open(clip).read()))
    pr.stdin.write("q\n"); pr.stdin.close(); print(pr.stdout.read()[-250:]); pr.wait()
