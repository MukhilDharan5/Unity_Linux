#!/usr/bin/env python3
"""Exercise the actual GTK display choices and outgoing extended-display request."""
import importlib.util,json,sys,traceback
from pathlib import Path
import gi
gi.require_version('Gtk','4.0');gi.require_version('Adw','1')
from gi.repository import Gio,GLib
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('unity',ROOT/'unity-gtk/unity.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
class Client:
 def __init__(self,changed,error): self.commands=[]; self.operations={};self.unlock_result={'state':'unlocked'}
 def manager(self,*args,**kwargs): pass
 def call(self,path,interface,method,signature='()',args=(),done=None,failed=None):
  if method=='Execute':
   feature,action,data=args; self.commands.append((feature,action,json.loads(data)))
   op=f'/org/unityconnect/operations/o_{len(self.commands):032x}'
   self.operations[op]=json.dumps({'feature':feature,'status':'completed' if feature=='unlock' else 'running','progress':100,
    'result':self.unlock_result if feature=='unlock' else {}})
   GLib.idle_add(lambda:(done(op),False)[1])
  elif method=='GetState' and path in self.operations: GLib.idle_add(lambda:(done(self.operations[path]),False)[1])
failures=[]
class App(module.App):
 def __init__(self): super().__init__();self.set_application_id('org.unityconnect.Unity.ExtendedDisplayTest');self.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
 def do_activate(self):
  self.win=module.Window(self,client_factory=Client);win=self.win
  win.path='/org/unityconnect/devices/d_'+'a'*32
  win.devices[win.path]={'Connected':True,'Name':'Test phone'};win.authorized=True
  win.capabilities={f:{'status':'available','reason':''} for f in ('screen','scrcpy','unlock')}
  win.render_capabilities();win.stack.set_visible_child_name('remote');win.present()
  GLib.timeout_add(300,self.check)
 def check(self):
  try:
   win=self.win
   def drain():
    for _ in range(100):
     if not GLib.MainContext.default().pending():break
     GLib.MainContext.default().iteration(False)
   win.phone_keyring=lambda action,value,done:done(0,'1234\n',False)
   win.screen_blank_switch.set_active(True);win.screen_extend_switch.set_active(True)
   assert not win.screen_blank_switch.get_active()
   win.screen_blank_switch.set_active(True);assert not win.screen_extend_switch.get_active()
   win.screen_extend_switch.set_active(True)
   win.screen_control_switch.set_active(False)
   assert win.screen_extend_switch.get_active(),'A second monitor does not require phone mouse/keyboard control'
   assert not win.client.commands,'Selecting a display option cannot start capture'
   win.start_screen('desktop')
   assert win.client.commands[-1]==('screen','start',{'source':'desktop','control':False,'blank_display':False,'extend_display':True})
   win.render_screen({'state':'streaming','source':'desktop','extended_display':True,'display_on':True,'display_available':False})
   assert not win.laptop_display_button.get_sensitive()
   assert not win.screen_blank_switch.get_sensitive() and not win.screen_extend_switch.get_sensitive()
   assert 'separate monitor' in win.screen_status.get_subtitle()
   assert len(win.client.commands)==1,'Rendering state cannot change the monitor layout'
   win.render_screen({});win.screen_control_switch.set_active(True);win.screen_blank_switch.set_active(True)
   win.start_screen('desktop')
   assert win.client.commands[-1]==('screen','start',{'source':'desktop','control':True,'blank_display':True,'extend_display':False})
   count=len(win.client.commands)
   win.render_scrcpy({'state':'streaming','control':True})
   assert not win.scrcpy_start.get_sensitive() and win.scrcpy_stop.get_sensitive()
   assert not win.scrcpy_control.get_sensitive()
   win.render_scrcpy({'state':'stopped'})
   assert win.scrcpy_start.get_sensitive() and not win.scrcpy_stop.get_sensitive()
   assert len(win.client.commands)==count,'Rendering scrcpy state must not start or stop capture'
   win.scrcpy_control.set_active(False);win.scrcpy_start.emit('clicked')
   assert win.client.commands[-1]==('unlock','unlock',{'credential':'1234'})
   assert win.mirror_pending and not win.scrcpy_start.get_sensitive()
   count=len(win.client.commands);win.start_screen('phone');assert len(win.client.commands)==count
   drain()
   assert win.client.commands[-1]==('scrcpy','start',{'control':False})
   assert not win.mirror_pending
   win.render_scrcpy({'state':'streaming'});win.scrcpy_stop.emit('clicked');assert win.client.commands[-1]==('scrcpy','stop',{})
   win.phone_keyring=lambda action,value,done:done(1,'',False)
   win.unlock_phone_button.emit('clicked');assert win.client.commands[-1]==('unlock','unlock',{})
   drain()
   win.phone_keyring=lambda action,value,done:done(0,'1234\n',False)
   win.unlock_phone_button.emit('clicked');assert win.client.commands[-1]==('unlock','unlock',{'credential':'1234'})
   drain();win.render_scrcpy({'state':'stopped'})
   win.start_screen('phone');drain();assert win.client.commands[-1]==('scrcpy','start',{'control':False})
   assert win.screen_viewer is None,'The main phone share action must use scrcpy, not the JPEG viewer'
   win.client.unlock_result={'state':'credential_required'}
   win.start_screen('phone');drain()
   assert win.client.commands[-1]==('scrcpy','start',{'control':False}),'Manual unlock in the viewer must remain available'
   pending=[]
   win.phone_keyring=lambda action,value,done:pending.append(done)
   win.start_screen('phone');assert win.mirror_pending
   count=len(win.client.commands);win.generation+=1
   win.render_scrcpy({});assert not win.mirror_pending
   pending.pop()(0,'1234\n',False);drain();assert len(win.client.commands)==count,'A stale unlock callback cannot start sharing on another connection'
   saved=[]
   win.phone_keyring=lambda action,value,done:(saved.append((action,value)),done(0,'',False))
   win.setup_phone_unlock();dialog=win.get_visible_dialog();assert dialog is not None
   first=dialog.get_extra_child().get_first_child();second=first.get_next_sibling()
   first.set_text('1234');second.set_text('different');assert not dialog.get_response_enabled('save')
   second.set_text('1234');assert dialog.get_response_enabled('save')
   dialog.emit('response','save');dialog.close()
   assert saved==[('store','1234')] and not first.get_text() and not second.get_text()
   print('GTK extended/main display selection, optional input, panel protection and quiet state checks passed',flush=True)
  except Exception: failures.append(traceback.format_exc())
  self.quit();return False
app=App();app.run([])
if failures:print('\n'.join(failures));sys.exit(1)
