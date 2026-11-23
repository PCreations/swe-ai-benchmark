# Copy tool that forks a background writer (xclip-like daemonizing); paste
# fails while the clipboard file does not exist.
import os, sys, time, tempfile, subprocess, signal
PROG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pwd_manager.py")
fake = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
clip = os.path.join(fake, "clip.txt")
home = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
def mk(copy):
    for name, b in [("pbcopy", copy), ("pbpaste", 'cat "%s"' % clip)]:
        p = os.path.join(fake, name); open(p, "w").write("#!/bin/sh\n%s\n" % b); os.chmod(p, 0o755)
mk('cat > "%s"' % clip)
env = dict(os.environ, HOME=home, PATH=fake+":"+os.environ["PATH"])
subprocess.run([sys.executable,PROG],input="masterkey1\nmasterkey1\nmasterkey1\na\nsite\n\nbob\nhunter2\n\n\nq\n",env=env,capture_output=True,text=True)
mk('d=$(cat); (sleep %s; printf %%s "$d" > "%s") >/dev/null 2>&1 &' % (sys.argv[1] if len(sys.argv)>1 else "3", clip))
os.path.exists(clip) and os.remove(clip)
pr = subprocess.Popen([sys.executable,PROG],stdin=subprocess.PIPE,stdout=subprocess.PIPE,env=env,text=True,start_new_session=True,bufsize=0)
t0=time.time()
pr.stdin.write("masterkey1\ns\nsite\np\n"); pr.stdin.flush()
buf = ""
while "Copied" not in buf:
    c = pr.stdout.read(1)
    if not c: break
    buf += c
print("Copied after %.2fs" % (time.time()-t0))
open(clip,"w").write("changed-by-other-app")
os.kill(pr.pid, signal.SIGINT); time.sleep(4)
print("after ctrl-c:", repr(open(clip).read()))
pr.stdin.write("q\n"); pr.stdin.close(); print(pr.stdout.read()[-200:]); pr.wait()
