# Slow clipboard tool: the test reacts to the "Copied" message, not to the file.
import os, sys, time, tempfile, subprocess, signal, threading
PROG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pwd_manager.py")
fake = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
clip = os.path.join(fake, "clip.txt"); open(clip, "w").write("")
for name, body in [("pbcopy", 'sleep 3; cat > "%s"' % clip), ("pbpaste", 'cat "%s"' % clip)]:
    p = os.path.join(fake, name); open(p, "w").write("#!/bin/sh\n%s\n" % body); os.chmod(p, 0o755)
home = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
env = dict(os.environ, HOME=home, PATH=fake+":"+os.environ["PATH"])
subprocess.run([sys.executable,PROG],input="masterkey1\nmasterkey1\nmasterkey1\na\nsite\n\nbob\nhunter2\n\n\nq\n",env=env,capture_output=True,text=True)
pr = subprocess.Popen([sys.executable,PROG],stdin=subprocess.PIPE,stdout=subprocess.PIPE,env=env,text=True,start_new_session=True,bufsize=0)
pr.stdin.write("masterkey1\ns\nsite\np\n"); pr.stdin.flush()
buf = ""
while "Copied" not in buf:
    c = pr.stdout.read(1)
    if not c: break
    buf += c
print("clip at Copied:", repr(open(clip).read()))
open(clip,"w").write("changed-by-other-app")
os.killpg(pr.pid, signal.SIGINT); time.sleep(5)
print("after ctrl-c:", repr(open(clip).read()))
pr.stdin.write("q\n"); pr.stdin.close(); pr.stdout.read(); pr.wait()
