"""Only for comparing relative spacing on a common top plane. No robot coordinates."""
import numpy as np
from pathlib import Path
for session,tag in [('20261213_111448_72018','yellow'),('20261213_111828_73584','red')]:
 root=Path('grasp_runs/sessions')/session/'dsh_detect'
 D=np.load(root/(tag+'_depth.npy'))
 K=np.load(root/(tag+'_K.npy'))
 centers=np.array([[666,446],[830,440],[671,590],[475,309]])
 def ray(px):return np.c_[px,np.ones(len(px))]@np.linalg.inv(K).T
 samples=[]
 for u,v in centers[1:]:
  yy,xx=np.mgrid[v-9:v+10,u-15:u+16]
  z=D[yy,xx].ravel()
  good=(z>0)&(np.abs(z.astype(float)-np.median(z[z>0]))<18)
  samples.extend((ray(np.c_[xx.ravel(),yy.ravel()])*z[:,None])[good])
 pts=np.array(samples)
 n=np.linalg.svd(pts-pts.mean(0),full_matrices=False)[-1][-1]
 h=n@pts.mean(0)
 r=ray(centers)
 xyz=r*(h/(r@n))[:,None]
 print(session,'plane fit RMS mm',round(np.mean((pts@n-h)**2)**.5,2),'top depth median for yellow valid count',np.sum(D[437:456,651:682]>0))
 for i in range(1,4):print('P0 to P%d mm'%i,round(np.linalg.norm(xyz[i]-xyz[0]),1))
 print('axes angle deg',round(np.degrees(np.arccos((xyz[1]-xyz[0])@(xyz[2]-xyz[0])/np.linalg.norm(xyz[1]-xyz[0])/np.linalg.norm(xyz[2]-xyz[0]))),2))
