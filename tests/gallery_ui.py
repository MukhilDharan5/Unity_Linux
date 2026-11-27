#!/usr/bin/env python3
"""The connectivity app delegates gallery UI without fetching media itself."""
import importlib.util
from pathlib import Path
from unittest.mock import patch
import gi
gi.require_version('Gtk','4.0');gi.require_version('Adw','1')
from gi.repository import Gio, GLib
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('unity',ROOT/'unity-gtk/unity.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
class Client:
 def __init__(self,*args):self.commands=[]
 def manager(self,*args,**kwargs):pass
 def call(self,*args,**kwargs):self.commands.append((args,kwargs))
failures=[]
class App(module.App):
 def __init__(self):
  super().__init__();self.set_application_id('org.unityconnect.Unity.GalleryTest');self.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
 def do_activate(self):
  window=module.Window(self,client_factory=Client)
  window.path='/org/unityconnect/devices/d_'+'a'*32
  window.devices[window.path]={'Connected':True,'Name':'Phone','Id':'a'*32}
  window.authorized=True
  window.capabilities={f:{'status':'available','reason':''} for f in ('photos','files')}
  window.render({'connected':True,'state':{}})
  before=len(window.client.commands)
  window.nav.select_row(window.pages['photos'])
  assert len(window.client.commands)==before,'Connectivity app requested media after gallery migration'
  assert not hasattr(window,'photos'),'Legacy eager gallery widgets remain active'
  with patch.object(module.Gio.Subprocess,'new') as launch:
   window.photos_button.emit('clicked')
   argv=launch.call_args.args[0]
   assert argv[-2:]==['--device','a'*32]
   assert 'gallery' in argv[0].lower()
  self.quit()
App().run([])
print('PASS: Unity delegates photos and videos to Unity Gallery')
