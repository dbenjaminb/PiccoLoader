"""Record a Picco's (or any 303a USB-Serial/JTAG device's) log with timestamps; reopens after resets.
Usage: $PY tools/picco-log.py SECONDS OUT.log [--no-reset]   (without --no-reset it first resets the device via RTS)
The log can hold the Wi-Fi network name and book titles: scrub before committing."""
import glob,subprocess,sys,time,serial
secs=float(sys.argv[1]); out=sys.argv[2]; reset='--no-reset' not in sys.argv
def port():
    for p in sorted(glob.glob('/dev/ttyACM*')):
        if 'ID_VENDOR_ID=303a' in subprocess.run(['udevadm','info','-q','property','-n',p],capture_output=True,text=True).stdout: return p
t0=time.time(); f=open(out,'w')
def w(x): f.write(f"[{time.time()-t0:8.3f}] {x}\n"); f.flush()
if reset:
    s=serial.Serial(port(),115200); s.dtr=False; s.rts=True; time.sleep(0.1); s.rts=False; s.close(); w('--- reset via RTS')
s=None; buf=b''
while time.time()-t0<secs:
    if s is None:
        p=port()
        if not p: time.sleep(0.05); continue
        try: s=serial.Serial(p,115200,timeout=0.1); pid=subprocess.run(['udevadm','info','-q','property','-n',p],capture_output=True,text=True).stdout; w('--- opened '+p+' '+[l for l in pid.split('\n') if 'ID_MODEL_ID' in l][0])
        except Exception as e: time.sleep(0.1); continue
    try: b=s.read(4096)
    except Exception as e: w(f'--- port lost: {e}'); s=None; continue
    buf+=b
    while b'\n' in buf:
        l,buf=buf.split(b'\n',1); w(l.decode('utf-8','replace').rstrip('\r'))
