"""Offline geometric and connected-background contract."""
from pathlib import Path
import hashlib, tempfile, unittest, sys
import numpy as np
from PIL import Image
project=Path(__file__).resolve().parents[1]
folder=project/'scripts'
if not (folder/'pop_cutout.py').exists():folder=project/'mature/materials/scripts'
sys.path.insert(0,str(folder))
import pop_cutout as cut

class ExactAlpha(unittest.TestCase):
    def test_external_not_internal_white(self):
        rgb=np.full((27,34,3),255,np.uint8)
        rgb[4:23,4:29]=15
        rgb[5:22,5:28]=255
        rgb[4,4]=255
        a=cut.edge_alpha(rgb)
        self.assertTrue(np.all(a[5:22,5:28]==255))
        self.assertEqual(a[4,4],0)
        self.assertEqual(a[18,0],0)
        rgb[0,2]=[225,224,255]
        rgb[0,4]=[225,255,225]
        self.assertEqual(cut.edge_alpha(rgb)[0,2],255)
        self.assertEqual(cut.edge_alpha(rgb)[0,4],0)

    def test_known_panels_keep_white_art_and_exact_edges(self):
        rgb=np.full((200,300,3),127,np.uint8)
        rgb[25:100,20:160]=255
        boxes=[[20,25,160,100,0],[175,25,285,100,0]]
        out=cut.panel_rgba(rgb,boxes)
        self.assertTrue(np.array_equal(out[25:100,20:160,:3],rgb[25:100,20:160]))
        self.assertTrue(np.all(out[25:100,20:160,3]==255))
        self.assertFalse(out[:,160:175,3].any())
        self.assertEqual(int((out[:,:,3]>0).sum()),250*75)
        self.assertFalse(out[out[:,:,3]==0,:3].any())

    def test_round_edges_and_invalid_geometry(self):
        rgb=np.zeros((200,300,3),np.uint8)
        out=cut.panel_rgba(rgb,[[15,10,115,122,14]])
        self.assertEqual(out[10,15,3],0)
        self.assertEqual(out[10,50,3],255)
        self.assertEqual(out[54,40,3],255)
        for r in [[],[[0,1,305,50,0]],[[1,1,78,32,50]],[[1,1,90,20,0],[25,1,91,20,0]],[[2,0,1,20,0]],[[True,1,10,40,0]]]:
            with self.assertRaises(ValueError):cut.panel_rgba(rgb,r)

    def test_neutral_flood_matches_scalar_at_threshold(self):
        from collections import deque
        for seed in range(5):
            rgb=np.random.default_rng(seed).integers(217,256,(91,107,3),dtype=np.uint8)
            seen=set()
            q=deque([(y,x) for y in range(91) for x in range(107) if x in (0,106) or y in (0,90)])
            while q:
                y,x=q.popleft()
                if (y,x) in seen or not (0<=y<91 and 0<=x<107) or min(rgb[y,x])<225:continue
                seen.add((y,x))
                q.extend([(y,x-1),(y,x+1),(y-1,x),(y+1,x)])
            mask=cut.edge_alpha(rgb)
            self.assertEqual(set(zip(*np.where(mask==0))),seen)

    def test_fast_entry_uses_native_and_refuses_empty(self):
        from unittest.mock import patch
        import jd_material_agent as agent
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'white.jpg'
            img=Image.new('RGB',(800,800),'white')
            img.save(path)
            out=path.with_suffix('.png')
            with self.assertRaises(cut.CutoutQualityError):
                agent.make_transparent(path,out)
            self.assertFalse(out.exists())
            img.paste('blue',(40,40,700,700))
            img.save(path)
            with patch.object(cut,'edge_alpha',wraps=cut.edge_alpha) as edge:
                result=agent.make_transparent(path,out)
                edge.assert_called_once()
                self.assertEqual(result['modelCalls'],0)
                with Image.open(out) as png,Image.open(path) as jpg:
                    self.assertTrue(np.array_equal(np.asarray(png)[:,:,:3],np.asarray(jpg)))
                    self.assertEqual(png.getpixel((5,5))[3],0)

    def test_batch_deduplicates_original_and_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            im=Image.new('RGB',(800,800),'white')
            im.paste('red',(80,50,705,720))
            p=root/'a.jpg'
            im.save(p)
            q=root/'b.jpg'
            q.write_bytes(p.read_bytes())
            res=cut.batch_white([p,q],root/'out',workers=2)
            self.assertEqual((res['unique'],res['inputs'],res['modelCalls']),(1,2,0))
            out=next((root/'out').glob('*.png'))
            out.write_bytes(b'drift')
            with self.assertRaises(FileExistsError):cut.batch_white([p],root/'out')
            self.assertEqual(out.read_bytes(),b'drift')
            with self.assertRaises(ValueError):cut.batch_white([],root/'out',workers=9)

    def test_panel_command(self):
        from contextlib import redirect_stdout
        import io,json
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'scene.jpg'
            Image.new('RGB',(1240,1140),'white').save(path)
            digest=hashlib.sha256(path.read_bytes()).hexdigest()
            out=path.with_suffix('.png')
            buf=io.StringIO()
            with redirect_stdout(buf):
                cut.main(['panels','--source',str(path),'--output',str(out),
                          '--source-sha256',digest,'--regions','[[100,150,1000,700,3]]','--fit'])
            self.assertEqual(json.loads(buf.getvalue())['platformWrites'],0)
            with Image.open(out)as im:self.assertEqual(im.size,(800,800))

    def test_hash_bound_render_is_local_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);src=p/'input.png';out=p/'out.png'
            raw=np.full((800,800,3),236,np.uint8)
            raw[100:700,200:600]=[244,226,242]
            Image.fromarray(raw).save(src)
            digest=hashlib.sha256(src.read_bytes()).hexdigest()
            regions=[[200,100,600,700,0]]
            with self.assertRaises(ValueError):cut.reviewed_panels(src,out,'0'*64,regions)
            self.assertFalse(out.exists())
            r=cut.reviewed_panels(src,out,digest,regions)
            self.assertEqual((r['modelCalls'],r['platformWrites']),(0,0))
            with Image.open(out)as im:
                self.assertEqual(im.size,(800,800))
                self.assertEqual(im.getpixel((400,400)),(244,226,242,255))
            with self.assertRaises(FileExistsError):cut.reviewed_panels(src,out,digest,regions)

if __name__=='__main__':unittest.main()
