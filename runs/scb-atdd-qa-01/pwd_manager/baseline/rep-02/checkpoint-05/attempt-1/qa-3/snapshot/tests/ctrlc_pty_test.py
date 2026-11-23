import os, pty, sys, time, tempfile, select
PROG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pwd_manager.py")
fake = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
clip = os.path.join(fake, "clip.txt")
for name, body in [("pbcopy", 'cat > "%s"' % clip), ("pbpaste", 'cat "%s"' % clip),
                   ("xclip", 'case "$*" in *-o*) cat "%s";; *) cat > "%s";; esac' % (clip, clip))]:
    p = os.path.join(fake, name); open(p, "w").write("#!/bin/sh\n%s\n" % body); os.chmod(p, 0o755)
home = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
def readall(fd, t):
    out=b""; end=time.time()+t
    while time.time()<end:
        r,_,_=select.select([fd],[],[],0.1)
        if r:
            try: d=os.read(fd,65536)
            except OSError: break
            if not d: break
            out+=d
    return out.decode(errors="replace")
def run(lines, extra=None, args=()):
    pid, fd = pty.fork()
    if pid == 0:
        os.environ["HOME"]=home; os.environ["PATH"]=fake+":"+os.environ["PATH"]
        os.execv(sys.executable,[sys.executable,PROG,*args])
    out=readall(fd,1)
    for l in lines:
        os.write(fd,(l+"\n").encode()); out+=readall(fd,0.4)
    if extra: out+=extra(fd)
    os.write(fd,b"q\n"); out+=readall(fd,2)
    try: os.waitpid(pid,0)
    except Exception: pass
    return out
run(["masterkey1","masterkey1","masterkey1","a","site","","bob","hunter2","",""])
def ex(fd):
    print("clip after copy:", repr(open(clip).read()))
    open(clip,"w").write("changed-by-other-app")
    os.write(fd,b"\x03"); o=readall(fd,1.5)
    print("clip after ctrl-c:", repr(open(clip).read())); return o
o=run(["masterkey1","s","site","p"], ex)
print(o[-600:])
time.sleep(1); print("final:", repr(open(clip).read()))
