"""Bake the 205 transparent product poses with Blender 4.5.

blender -b -t 4 --python tools/render_product.py -- /path/to/airpods-pro.usdz case
Repeat for left, right, seated-left, seated-right. Source: THIRD_PARTY_NOTICES.md.
"""
import sys
import argparse
from pathlib import Path
from mathutils import Matrix
parser = argparse.ArgumentParser()
parser.add_argument('model', type=Path)
parser.add_argument('group', choices=('case', 'left', 'right', 'seated-left', 'seated-right', 'focus-left', 'focus-right'))
parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parents[1] / 'airpods_panel/assets/product')
parser.add_argument('--frames', type=int, nargs='+')
parser.add_argument('--samples', type=int, default=32)
parser.add_argument('--smooth-case', action=argparse.BooleanOptionalAction, default=True)
args = parser.parse_args(sys.argv[sys.argv.index('--') + 1:])
model, group, out = args.model.resolve(), args.group, args.output
import bpy, math
from mathutils import Vector
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.wm.usd_import(filepath=str(model))
s=bpy.context.scene
s.render.engine='CYCLES'; s.cycles.samples=24; s.cycles.use_denoising=True
s.render.resolution_x=1200; s.render.resolution_y=1000; s.render.resolution_percentage=100
s.render.film_transparent=True
s.world=bpy.data.worlds.new('Studio'); s.world.color=(.35,.35,.35)
def light(name,loc,energy,size):
 data=bpy.data.lights.new(name,'AREA'); data.energy=energy; data.shape='DISK'; data.size=size
 obj=bpy.data.objects.new(name,data); s.collection.objects.link(obj); obj.location=loc; obj.rotation_euler=(Vector((0,0,0))-obj.location).to_track_quat('-Z','Y').to_euler()
light('Key',(-.10,-.13,.14),8,.12);light('Fill',(.12,-.03,.06),4,.10);light('Rim',(.03,.10,.12),7,.08)
cam=bpy.data.cameras.new('Camera'); co=bpy.data.objects.new('Camera',cam); s.collection.objects.link(co); s.camera=co
co.location=(.06,-.22,.065); target=Vector((0,0,.008)); co.rotation_euler=(target-co.location).to_track_quat('-Z','Y').to_euler();cam.type='ORTHO';cam.ortho_scale=.115
s.view_settings.view_transform='AgX'
s.render.image_settings.file_format='PNG';s.render.image_settings.color_mode='RGBA'
s=bpy.context.scene
s.cycles.samples=16;s.render.resolution_x=1000;s.render.resolution_y=800
for o in bpy.data.objects:
 if o.type=='LIGHT': o.data.energy*=.14
s.world.color=(.12,.12,.12)
s.camera.location=(.018,-.23,.045)
s.camera.rotation_euler=(Vector((0,0,.004))-s.camera.location).to_track_quat('-Z','Y').to_euler()
s.camera.data.ortho_scale=.103
meshes=[o for o in bpy.data.objects if o.type=='MESH']
def under(o,name):
 while o:
  if o.name==name:return True
  o=o.parent
 return False
left=[o for o in meshes if under(o,'BLvfImZvTRtJYtd')]
right=[o for o in meshes if under(o,'bqtvQbjelRVbbzz')]
lid=[o for o in meshes if under(o,'kpaqGvvhsGowTJD')]
case=[o for o in meshes if o not in left+right]
original={o.name:o.matrix_world.copy() for o in meshes}
# The source lid is opened 115 degrees about its actual hinge. Recover the
# closed transform and hinge from that transform instead of approximating them.
lid_root = bpy.data.objects['kpaqGvvhsGowTJD']
closed_root = lid_root.parent.matrix_world.copy()
open_delta = lid_root.matrix_world @ closed_root.inverted()
hinge_angle = open_delta.to_euler().x
cosine, sine = math.cos(hinge_angle), math.sin(hinge_angle)
d = 1 - cosine
ty, tz = open_delta.translation.y, open_delta.translation.z
hinge = Vector((0, (d * ty - sine * tz) / (d*d + sine*sine),
               (sine * ty + d * tz) / (d*d + sine*sine)))
closed_lid = {o.name: open_delta.inverted() @ original[o.name] for o in lid}
# A closed lid must clear the body by the model's narrow seam, not intersect it.
outer_lid = bpy.data.objects['lLRBiUEDBcysTnb']
body = bpy.data.objects['PbyprcDTNELITty']
seam = min((closed_lid[outer_lid.name] @ v.co).z for v in outer_lid.data.vertices) - max(
    (original[body.name] @ v.co).z for v in body.data.vertices)
assert 0 < seam < .0003, f'Invalid closed lid seam: {seam} m'
print(f'Lid travel: {abs(math.degrees(hinge_angle)):.3f} degrees; seam: {seam * 1000:.3f} mm')
if args.smooth_case:
    for name in ('lLRBiUEDBcysTnb', 'PbyprcDTNELITty', 'KTcvXtIbSdrwngW'):
        obj = bpy.data.objects[name]
        bpy.context.view_layer.objects.active = obj
        bpy.ops.mesh.customdata_custom_splitnormals_clear()
# Flatten object parenting so all transforms below are in metres in world space.
for o in meshes:
 o.parent=None;o.matrix_world=original[o.name]
def pose(openness,l,r):
 rotation=Matrix.Translation(hinge)@Matrix.Rotation(hinge_angle*openness,4,'X')@Matrix.Translation(-hinge)
 for o in lid:o.matrix_world=rotation@closed_lid[o.name]
 for group,amount,sign in ((left,l,-1),(right,r,1)):
  offset=Vector((sign*.009*amount,.010*(1-amount),-.033*(1-amount)))
  pivot=Vector((sign*.017,-.01,.03))
  turn=Matrix.Translation(pivot)@Matrix.Rotation(math.radians(-30)*(1-amount),4,'X')@Matrix.Translation(-pivot)
  for o in group:o.matrix_world=Matrix.Translation(offset)@turn@original[o.name]

out.mkdir(parents=True, exist_ok=True)
for light in [obj for obj in bpy.data.objects if obj.type=='LIGHT']:
    light.data.shape='RECTANGLE'
    light.data.size_y=.24
s.cycles.samples=args.samples
focus = group.startswith('focus-')
if focus:
    s.render.resolution_percentage = 300
    s.cycles.samples = 32
    # Render only the product's area, retaining the source camera's registration.
    # Small decoded textures avoid a first-use hitch when both pods grow at once.
    x0, y0, x1, y1 = (158, 38, 388, 348) if group == 'focus-left' else (594, 46, 826, 352)
    s.render.use_border = True
    s.render.use_crop_to_border = True
    s.render.border_min_x, s.render.border_max_x = x0 / 1000, x1 / 1000
    s.render.border_min_y, s.render.border_max_y = 1 - y1 / 800, 1 - y0 / 800
for i in (args.frames if args.frames is not None else [40] if focus else range(41)):
    if not 0 <= i <= 40:
        raise ValueError('Frame must be between 0 and 40')
    t=i/40
    pose(t,0,0) if group in ('case','seated-left','seated-right') else pose(1,t if group in ('left', 'focus-left') else 0,t if group in ('right', 'focus-right') else 0)
    for obj in meshes:
        obj.hide_render=False
        obj.is_holdout=False
        if group=='case':
            obj.hide_render=obj in left+right
        else:
            active=left if group in ('left','seated-left','focus-left') else right
            obj.hide_render=obj in (right if active is left else left)
            if obj in case:
                obj.is_holdout=True
                if group in ('left','right','focus-left','focus-right') and obj in lid:obj.hide_render=True
    s.render.filepath=str(out/f'{group}-{i:02}.png')
    bpy.ops.render.render(write_still=True)
