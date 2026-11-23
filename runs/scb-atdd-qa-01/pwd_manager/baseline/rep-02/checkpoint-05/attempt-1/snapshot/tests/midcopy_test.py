# Ctrl-C while a slow copy tool is still running: it must not write later.
import os, sys, time, tempfile, subprocess, signal
PROG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pwd_manager.py")
fake = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
clip = os.path.join(fake, "clip.txt"); open(clip, "w").write("")
home = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
def mk(body):
    for name, b in [("pbcopy", body), ("pbpaste", 'cat "%s"' % clip)]:
        p = os.path.join(fake, name); open(p, "w").write("#!/bin/sh\n%s\n" % b); os.chmod(p, 0o755)
mk('cat > "%s"' % clip)
env = dict(os.environ, HOME=home, PATH=fake+":"+os.environ["PATH"])
subprocess.run([sys.executable,PROG],input="masterkey1\nmasterkey1\nmasterkey1\na\nsite\n\nbob\nhunter2\n\n\nq\n",env=env,capture_output=True,text=True)
mk('d=$(cat); sleep 2; printf %%s "$d" > "%s"' % clip)
pr = subprocess.Popen([sys.executable,PROG],stdin=subprocess.PIPE,stdout=subprocess.PIPE,env=env,text=True,start_new_session=True)
pr.stdin.write("masterkey1\ns\nsite\np\n"); pr.stdin.flush()
time.sleep(1.2)
open(clip,"w").write("changed-by-other-app")
os.killpg(pr.pid, signal.SIGINT); time.sleep(3)
print("after ctrl-c:", repr(open(clip).read()))
pr.stdin.write("q\n"); pr.stdin.close(); print(pr.stdout.read()[-300:]); pr.wait()
