#!/usr/bin/env python3
import base64,csv,io,ipaddress,json,os,platform,queue,re,secrets,shlex,shutil,socket,subprocess,sys,tempfile,threading,time,urllib.request
import tkinter as tk
from tkinter import ttk,messagebox
from pathlib import Path
VERSION='1.0.0'
API='https://www.vpngate.net/api/iphone/'
ACCENT='#1d6982'
BG,PAPER,INK,MUTED,LINE='#f2f5f6','#ffffff','#182d36','#536a73','#dce5e8'
SYSTEM=platform.system()
def get_url(url,cap):
    req=urllib.request.Request(url,headers={'User-Agent':'FreeVPN/'+VERSION})
    with urllib.request.urlopen(req,timeout=18) as r:
        if not r.geturl().startswith('https://'): raise ValueError('Insecure redirect refused')
        data=r.read(cap+1)
    if len(data)>cap: raise ValueError('Response too large')
    return data
def make_config(raw,ip):
    if not ipaddress.IPv4Address(ip).is_global: raise ValueError('Non-public relay')
    def opt(name):
        m=re.search(r'^\s*'+re.escape(name)+r'(?:[ \t]+([^\r\n#;]*))?[ \t]*$',raw,re.M|re.I)
        return m.group(1).strip() if m and m.group(1) else ''
    remote=opt('remote').split()
    if len(remote)<2 or not remote[1].isdigit() or not 1<=int(remote[1])<=65535: raise ValueError('Invalid relay port')
    proto=(remote[2] if len(remote)>2 else opt('proto') or 'udp').lower()
    proto={'tcp':'tcp-client','tcp4':'tcp4-client','tcp-client':'tcp-client','tcp4-client':'tcp4-client','udp':'udp','udp4':'udp4'}.get(proto)
    if not proto: raise ValueError('Unsupported protocol')
    cipher=(opt('cipher') or 'AES-128-CBC').upper()
    if cipher not in ('AES-128-CBC','AES-256-CBC','AES-128-GCM','AES-256-GCM','CHACHA20-POLY1305'): raise ValueError('Unsupported cipher')
    auth=(opt('auth') or 'SHA1').upper()
    if auth not in ('SHA1','SHA256','SHA384','SHA512'): raise ValueError('Unsupported digest')
    out=['client','dev tun','proto '+proto,f'remote {ip} {int(remote[1])}','nobind','persist-key','persist-tun','resolv-retry 10','connect-retry 2 5','connect-retry-max 3','verb 3','auth-nocache','cipher '+cipher,'auth '+auth,'data-ciphers AES-256-GCM:AES-128-GCM:CHACHA20-POLY1305:AES-256-CBC:AES-128-CBC','data-ciphers-fallback '+cipher,'redirect-gateway def1','dhcp-option DNS 1.1.1.1','dhcp-option DNS 1.0.0.1','script-security 1']
    if opt('remote-cert-tls')=='server': out.append('remote-cert-tls server')
    for tag in ('ca','cert','key','tls-auth','tls-crypt'):
        block=re.search(r'^\s*<'+tag+r'>\s*\n(.*?)^\s*</'+tag+r'>\s*$',raw,re.M|re.S|re.I)
        if not block:
            if tag=='ca': raise ValueError('No relay CA')
            continue
        body=block.group(1).strip()
        if not body or '<' in body or '>' in body or '\x00' in body or len(body)>50000: raise ValueError('Malformed inline certificate')
        out.extend(['<'+tag+'>',body,'</'+tag+'>'])
    if opt('key-direction') in ('0','1'): out.append('key-direction '+opt('key-direction'))
    return '\n'.join(out)+'\n',bool(re.search(r'^\s*auth-user-pass(?:[ \t]|$)',raw,re.M|re.I))
def parse_feed(raw):
    lines=raw.decode('utf-8-sig','replace').splitlines()
    start=next((i for i,x in enumerate(lines) if x.startswith('#HostName,')),None)
    if start is None: raise ValueError('Invalid VPN Gate directory')
    rows=[]; seen=set()
    for r in csv.DictReader([lines[start][1:]]+[x for x in lines[start+1:] if x and not x.startswith('*')]):
        try:
            ip=str(ipaddress.IPv4Address(r['IP']))
            if not ipaddress.ip_address(ip).is_global or ip in seen: continue
            country=r['CountryLong'].strip()[:60]; code=r['CountryShort'].strip().upper()
            if not country or not re.fullmatch('[A-Z]{2}',code): continue
            profile=base64.b64decode(r['OpenVPN_ConfigData_Base64'],validate=True).decode('utf-8-sig')
            if len(profile)>100000: continue
            config,auth=make_config(profile,ip)
            rows.append(dict(ip=ip,country=country,code=code,score=int(r['Score']),ping=int(r['Ping']) if r['Ping'].isdigit() else -1,speed=max(0,int(r['Speed'])),config=config,auth=auth))
            seen.add(ip)
        except (ValueError,KeyError,TypeError,UnicodeError,AttributeError): continue
    if not rows: raise ValueError('No compatible public relays returned')
    return sorted(rows,key=lambda x:x['score'],reverse=True)
def checked(cmd,timeout=20):
    r=subprocess.run(cmd,text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout,creationflags=subprocess.CREATE_NO_WINDOW if SYSTEM=='Windows' else 0)
    if r.returncode: raise RuntimeError((r.stderr or r.stdout or 'Command failed').strip()[-450:])
    return r.stdout
class Tunnel:
    def __init__(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='freevpn-'); self.dir=Path(self.tmp.name); self.proc=None; self.sock=None; self.pidfile=self.dir/'pid'; self.log=self.dir/'openvpn.log'; self.started_mac=False; self.uuid=None
    def connect(self,relay):
        p=self.dir/'FreeVPN.ovpn'; p.write_text(relay['config'],encoding='utf-8')
        if SYSTEM=='Linux':
            if relay['auth']: p.write_text(relay['config']+'auth-user-pass\n',encoding='utf-8')
            output=checked(['nmcli','connection','import','type','openvpn','file',str(p)])
            m=re.search(r'\(([0-9a-fA-F-]{36})\)',output)
            if not m: raise RuntimeError('Could not identify imported NetworkManager profile')
            self.uuid=m.group(1)
            args=['nmcli','connection','modify','uuid',self.uuid,'connection.id','FreeVPN '+relay['country']+' '+relay['ip'],'connection.autoconnect','no','ipv4.never-default','no','ipv4.ignore-auto-dns','yes','ipv4.dns','1.1.1.1,1.0.0.1','ipv4.dns-priority','-50','ipv6.method','disabled']
            if relay['auth']: args+=['vpn.user-name','vpn','+vpn.data','password-flags=0','vpn.secrets','password=vpn']
            checked(args); checked(['nmcli','-w','45','connection','up','uuid',self.uuid],55)
            if not self.alive(): raise RuntimeError('VPN did not activate')
            return
        if SYSTEM=='Windows':
            paths=[Path(os.environ.get('ProgramFiles',r'C:\Program Files'))/'OpenVPN'/'bin'/'openvpn.exe',Path(os.environ.get('ProgramFiles(x86)',r'C:\Program Files (x86)'))/'OpenVPN'/'bin'/'openvpn.exe']
            exe=shutil.which('openvpn') or next((str(x) for x in paths if x.is_file()),None)
        elif SYSTEM=='Darwin':
            exe=shutil.which('openvpn') or next((x for x in ('/opt/homebrew/sbin/openvpn','/usr/local/sbin/openvpn','/opt/homebrew/bin/openvpn','/usr/local/bin/openvpn') if Path(x).is_file()),None)
        else: raise RuntimeError('Unsupported operating system')
        if not exe: raise RuntimeError('Install OpenVPN first. Windows: openvpn.net/community-downloads/; macOS: brew install openvpn')
        password=secrets.token_hex(24); pw=self.dir/'management.txt'; pw.write_text(password+'\n'); os.chmod(pw,0o600)
        with socket.socket() as reserve:
            reserve.bind(('127.0.0.1',0)); port=reserve.getsockname()[1]
        cmd=[exe,'--config',str(p),'--management','127.0.0.1',str(port),str(pw),'--log',str(self.log),'--writepid',str(self.pidfile)]
        if relay['auth']:
            creds=self.dir/'auth.txt'; creds.write_text('vpn\nvpn\n'); os.chmod(creds,0o600); cmd+=['--auth-user-pass',str(creds)]
        if SYSTEM=='Windows':
            cmd+=['--block-outside-dns']
            self.proc=subprocess.Popen(cmd,creationflags=subprocess.CREATE_NO_WINDOW,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        else:
            cmd+=['--daemon']; checked(['/usr/bin/osascript','-e','do shell script '+json.dumps(shlex.join(cmd))+' with administrator privileges'],90); self.started_mac=True
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            try: self.sock=socket.create_connection(('127.0.0.1',port),timeout=2); break
            except OSError:
                if self.proc and self.proc.poll() is not None: break
                time.sleep(.25)
        if not self.sock: raise RuntimeError('OpenVPN did not start. '+self.tail())
        self.sock.settimeout(3); buf=b''
        while b'ENTER PASSWORD:' not in buf and len(buf)<4096:
            part=self.sock.recv(512)
            if not part: raise RuntimeError('OpenVPN management closed')
            buf+=part
        if b'ENTER PASSWORD:' not in buf: raise RuntimeError('Missing management password prompt')
        self.sock.sendall((password+'\nstate on\nstate\n').encode()); self.sock.settimeout(1); deadline=time.monotonic()+50; buf=b''
        while time.monotonic()<deadline:
            try: part=self.sock.recv(8192)
            except socket.timeout: continue
            if not part: break
            buf+=part
            if b',CONNECTED,SUCCESS,' in buf: return
            if b'AUTH_FAILED' in buf or b',EXITING,' in buf: break
            if len(buf)>64000: buf=buf[-16000:]
        raise RuntimeError('OpenVPN failed to establish a tunnel. '+self.tail())
    def tail(self):
        try: return self.log.read_text(errors='replace')[-350:]
        except OSError: return ''
    def alive(self):
        if SYSTEM=='Linux': return bool(self.uuid and self.uuid in checked(['nmcli','-t','-f','UUID','connection','show','--active']).splitlines())
        if not self.sock or (self.proc and self.proc.poll() is not None): return False
        self.sock.settimeout(2)
        try:
            self.sock.sendall(b'state\n'); buf=b''
            while b'END' not in buf and len(buf)<64000:
                chunk=self.sock.recv(8192)
                if not chunk: return False
                buf+=chunk
            states=re.findall(rb'\d+,([A-Z_]+),[^\r\n]*',buf)
            return bool(states and states[-1]==b'CONNECTED')
        except OSError: return False
        finally:
            if self.sock: self.sock.settimeout(1)
    def disconnect(self):
        if self.uuid:
            try: checked(['nmcli','-w','15','connection','down','uuid',self.uuid],20)
            except RuntimeError: pass
            checked(['nmcli','connection','delete','uuid',self.uuid]); self.uuid=None
        if self.sock:
            try: self.sock.sendall(b'signal SIGTERM\n')
            except OSError: pass
            self.sock.close(); self.sock=None
        if self.proc:
            try: self.proc.wait(timeout=8)
            except subprocess.TimeoutExpired: self.proc.terminate(); self.proc.wait(timeout=5)
            self.proc=None
        if self.started_mac:
            for _ in range(30):
                if not self.pidfile.exists(): break
                time.sleep(.2)
            if self.pidfile.exists(): raise RuntimeError('OpenVPN may still be running. Stop it before closing FreeVPN.')
            self.started_mac=False
        self.tmp.cleanup()
class App:
    def __init__(self,root):
        self.root=root; self.rows=[]; self.visible=[]; self.tunnel=None; self.state='idle'; self.events=queue.Queue(); self.fetching=False; self.checking=False; self.closing=False; self.relay=None
        root.title('FreeVPN'); root.configure(bg=BG); root.resizable(False,False); root.geometry(f'390x604+{max(0,root.winfo_screenwidth()-414)}+{max(0,root.winfo_screenheight()-680)}'); root.protocol('WM_DELETE_WINDOW',self.close); root.attributes('-topmost',True)
        style=ttk.Style(root); style.theme_use('clam')
        style.configure('TCombobox',fieldbackground=PAPER,background=PAPER,foreground=INK,arrowcolor=ACCENT,bordercolor=LINE,padding=7)
        style.map('TCombobox',fieldbackground=[('readonly',PAPER)],foreground=[('readonly',INK)])
        style.configure('Treeview',background=PAPER,fieldbackground=PAPER,foreground=INK,borderwidth=0,rowheight=35,font=('TkDefaultFont',10))
        style.configure('Treeview.Heading',background='#e8eef0',foreground=MUTED,relief='flat',padding=5,font=('TkDefaultFont',9,'bold'))
        style.map('Treeview',background=[('selected','#dcecf1')],foreground=[('selected',INK)])
        header=tk.Frame(root,bg=BG); header.pack(fill='x',padx=20,pady=(15,10))
        icon=tk.Canvas(header,width=32,height=32,bg=BG,highlightthickness=0); icon.pack(side='left'); icon.create_polygon(16,2,29,7,28,19,23,26,16,30,9,26,4,19,3,7,fill=ACCENT,smooth=True); icon.create_line(10,15,14,19,22,10,fill='white',width=2.5,capstyle='round',joinstyle='round')
        self.label(header,'FreeVPN',17,True).pack(side='left',padx=8); self.pinbtn=self.button(header,'Unpin',self.pin,False,True); self.pinbtn.pack(side='right')
        hero=tk.Frame(root,bg=PAPER,highlightbackground=LINE,highlightthickness=1); hero.pack(fill='x',padx=20)
        self.mark=tk.Canvas(hero,width=72,height=72,bg=PAPER,highlightthickness=0); self.mark.pack(pady=(15,4))
        self.title=self.label(hero,'Not connected',17,True,PAPER); self.title.pack()
        self.subtitle=self.label(hero,'Your regular connection is active',10,False,PAPER,MUTED); self.subtitle.pack(pady=(5,13))
        self.action=self.button(hero,'Connect',self.toggle,True); self.action.pack(fill='x',padx=20,pady=(0,15)); self.action.config(state='disabled')
        row=tk.Frame(root,bg=BG); row.pack(fill='x',padx=20,pady=(15,5)); self.label(row,'Locations',13,True).pack(side='left'); self.refresh_btn=self.button(row,'Refresh',self.refresh,False,True); self.refresh_btn.pack(side='right')
        self.country=tk.StringVar(value='All locations'); self.filter=ttk.Combobox(root,textvariable=self.country,values=['All locations'],state='readonly'); self.filter.pack(fill='x',padx=20); self.filter.bind('<<ComboboxSelected>>',lambda _:self.populate())
        area=tk.Frame(root,bg=PAPER,highlightbackground=LINE,highlightthickness=1); area.pack(fill='both',expand=True,padx=20,pady=(8,0))
        self.tree=ttk.Treeview(area,columns=('country','ping','speed'),show='headings',selectmode='browse',height=5)
        for name,label,width in [('country','Location',178),('ping','Ping',66),('speed','Mbps',74)]:
            self.tree.heading(name,text=label); self.tree.column(name,width=width,anchor='w' if name=='country' else 'center',stretch=name=='country')
        scroll=ttk.Scrollbar(area,orient='vertical',command=self.tree.yview); self.tree.configure(yscrollcommand=scroll.set); scroll.pack(side='right',fill='y'); self.tree.pack(side='left',fill='both',expand=True)
        self.tree.bind('<<TreeviewSelect>>',lambda _:self.update_selection()); self.tree.bind('<Double-1>',lambda _:self.toggle() if self.state=='idle' else None)
        self.info=self.label(root,'Loading free relay directory...',9,False,BG,MUTED); self.info.pack(anchor='w',padx=20,pady=(7,2))
        foot=tk.Frame(root,bg=BG); foot.pack(fill='x',padx=20,pady=(0,11)); self.label(foot,'VPN Gate  •  Volunteer relays',9,False,BG,MUTED).pack(side='left'); self.button(foot,'About',self.about,False,True).pack(side='right')
        self.paint(); root.after(100,self.refresh); root.after(100,self.pump); root.after(5000,self.monitor)
    def label(self,parent,text,size,bold=False,bg=BG,fg=INK):
        return tk.Label(parent,text=text,font=('TkDefaultFont',size,'bold' if bold else 'normal'),bg=bg,fg=fg)
    def button(self,parent,text,command,primary=False,small=False):
        return tk.Button(parent,text=text,command=command,font=('TkDefaultFont',10 if small else 12,'bold'),relief='flat',bd=0,highlightthickness=0,bg=ACCENT if primary else parent['bg'],fg='white' if primary else ACCENT,activebackground='#15556b' if primary else '#e1eaed',activeforeground='white' if primary else ACCENT,disabledforeground='#78909a',cursor='hand2',padx=10,pady=4 if small else 10)
    def pin(self):
        now=not bool(self.root.attributes('-topmost')); self.root.attributes('-topmost',now); self.pinbtn.config(text='Unpin' if now else 'Pin')
    def paint(self):
        c=self.mark; c.delete('all'); color=ACCENT if self.state=='connected' else '#8299a2'; c.create_oval(2,2,70,70,fill='#e4f0f3' if self.state=='connected' else '#edf1f2',outline=''); c.create_oval(10,10,62,62,outline=color,width=2); c.create_arc(24,18,48,42,start=0,extent=180,style='arc',outline=color,width=3); c.create_rectangle(22,31,50,51,fill=color,outline=''); c.create_oval(34,37,38,41,fill='white',outline=''); c.create_line(36,40,36,45,fill='white',width=2)
    def set_state(self,state,detail=''):
        self.state=state; self.paint(); title,button={'idle':('Not connected','Connect'),'connecting':('Connecting...','Connecting...'),'connected':('Connected','Disconnect'),'disconnecting':('Disconnecting...','Disconnecting...'),'error':('Check connection','Retry disconnect')}[state]
        self.title.config(text=title); self.subtitle.config(text=detail or 'Your regular connection is active'); self.action.config(text=button,state='normal' if state in ('connected','error') or (state=='idle' and self.tree.selection()) else 'disabled')
        self.filter.config(state='readonly' if state=='idle' else 'disabled'); self.refresh_btn.config(state='normal' if state=='idle' and not self.fetching else 'disabled')
    def work(self,kind,fn):
        def task():
            try: self.events.put((kind,True,fn()))
            except Exception as e: self.events.put((kind,False,str(e)))
        threading.Thread(target=task,daemon=True).start()
    def refresh(self):
        if self.fetching or self.state!='idle': return
        self.fetching=True; self.refresh_btn.config(state='disabled'); self.info.config(text='Fetching VPN Gate relays...'); self.work('feed',lambda:parse_feed(get_url(API,25000000)))
    def populate(self):
        selected=self.country.get(); self.visible=[r for r in self.rows if selected=='All locations' or r['country']==selected]; self.tree.delete(*self.tree.get_children())
        for i,r in enumerate(self.visible): self.tree.insert('','end',iid=str(i),values=(r['country']+' · '+r['code'],str(r['ping'])+' ms' if r['ping']>=0 else '—',f"{r['speed']/1e6:.0f}"))
        if self.visible: self.tree.selection_set('0'); self.tree.see('0')
        self.update_selection(); self.info.config(text=f'{len(self.visible)} relays · reported speeds, not guarantees')
    def update_selection(self):
        if self.state=='idle':
            sel=self.tree.selection(); self.action.config(state='normal' if sel else 'disabled'); self.subtitle.config(text=('Selected: '+self.visible[int(sel[0])]['country']) if sel else 'Choose an available relay')
    def toggle(self):
        if self.state in ('connected','error'):
            if self.checking: return
            self.set_state('disconnecting','Removing the VPN tunnel...'); self.work('down',self.tunnel.disconnect); return
        if self.state!='idle' or not self.tree.selection(): return
        self.relay=self.visible[int(self.tree.selection()[0])]; self.set_state('connecting',self.relay['country']+' · '+self.relay['ip']); self.tunnel=Tunnel(); self.work('up',lambda:self.tunnel.connect(self.relay))
    def monitor(self):
        if self.state=='connected' and not self.checking: self.checking=True; self.work('health',self.tunnel.alive)
        self.root.after(5000,self.monitor)
    def pump(self):
        try:
            while True:
                kind,ok,value=self.events.get_nowait()
                if kind=='feed':
                    self.fetching=False
                    if ok:
                        self.rows=value; self.filter.config(values=['All locations']+sorted({r['country'] for r in value})); self.country.set('All locations'); self.populate()
                    else: self.info.config(text='Directory unavailable. Try Refresh.'); messagebox.showwarning('FreeVPN',str(value),parent=self.root)
                    self.refresh_btn.config(state='normal' if self.state=='idle' else 'disabled')
                elif kind=='up':
                    if ok:
                        self.set_state('connected',self.relay['country']+' · '+self.relay['ip']); self.work('ip',lambda:get_url('https://api.ipify.org',100).decode().strip())
                    else: messagebox.showerror('Connection failed',str(value),parent=self.root); self.set_state('disconnecting','Cleaning up...'); self.work('down',self.tunnel.disconnect)
                elif kind=='ip' and self.state=='connected':
                    if ok:
                        try: self.info.config(text='Public IP: '+str(ipaddress.ip_address(value)))
                        except ValueError: pass
                    else: self.info.config(text='Tunnel active; public IP check unavailable')
                elif kind=='health':
                    self.checking=False
                    if self.state=='connected' and (not ok or not value): self.set_state('disconnecting','Tunnel lost. Cleaning up...'); self.work('down',self.tunnel.disconnect)
                    elif self.closing and self.state=='connected': self.toggle()
                elif kind=='down':
                    if ok:
                        self.tunnel=None; self.set_state('idle'); self.update_selection(); self.info.config(text='VPN disconnected')
                        if self.closing: self.root.destroy(); return
                    else: self.closing=False; self.set_state('error','Could not verify tunnel cleanup'); messagebox.showerror('FreeVPN',str(value),parent=self.root)
        except queue.Empty: pass
        self.root.after(100,self.pump)
    def close(self):
        if self.state in ('connecting','disconnecting'): return
        if self.state in ('connected','error'):
            if messagebox.askyesno('FreeVPN','Disconnect the VPN and quit?',parent=self.root): self.closing=True; self.toggle()
        else: self.root.destroy()
    def about(self):
        messagebox.showinfo('About FreeVPN',f'FreeVPN {VERSION}\n\nUses public volunteer VPN Gate relays; no account or fee. Relay operators may log or inspect unencrypted traffic. Locations and speeds are not guaranteed. No kill switch; IPv6 or DNS traffic may bypass the tunnel, especially on macOS. Public IP check: api.ipify.org. Not a high-trust privacy service.\n\nWindows/macOS require separately installed OpenVPN. On macOS configure DNS manually if needed.',parent=self.root)
def self_test():
    raw='client\nremote vpn.example 443\nproto tcp\ncipher AES-128-CBC\n<ca>\n-----BEGIN CERTIFICATE-----\nABC\n-----END CERTIFICATE-----\n</ca>\nauth-user-pass\nup /tmp/bad\nplugin /tmp/bad.so\n'
    conf,auth=make_config(raw,'8.8.8.8'); assert auth and 'remote 8.8.8.8 443' in conf and 'plugin' not in conf and '/tmp/bad' not in conf
    columns=['HostName','IP','Score','Ping','Speed','CountryLong','CountryShort','OpenVPN_ConfigData_Base64']; s=io.StringIO(); w=csv.writer(s); w.writerow(columns); w.writerow(['test','8.8.8.8','100','20','1000000','Test','TS',base64.b64encode(raw.encode()).decode()]); w.writerow(['bad','127.0.0.1','100','20','1000000','Test','TS',base64.b64encode(raw.encode()).decode()]); rows=parse_feed(('*vpn_servers\n#'+s.getvalue()+'*\n').encode()); assert len(rows)==1 and rows[0]['speed']==1000000
    print('FreeVPN parser and profile safety checks passed')
if __name__=='__main__':
    if '--self-test' in sys.argv: self_test()
    else:
        root=tk.Tk(); App(root); root.mainloop()
