"""Vectorized benchmark filters in local metric coordinates (x east, y north).
State kept per vehicle. No truth is supplied to any filter.
"""
import numpy as np

R = 15.0 ** 2

class Filter:
    def __init__(self, kind, n):
        self.kind, self.n = kind, n
        self.pos = np.zeros((n,2))
        if kind in ("cv","ca"):
            self.dim = 2 if kind=="cv" else 3
            self.s = np.zeros((n,2,self.dim))
            self.P = np.broadcast_to(np.diag([R, 4., 1.][:self.dim]),(n,2,self.dim,self.dim)).copy()
        elif kind=="ekf":
            # x, y, speed, heading, turn rate; initialized using first two observed positions.
            self.s = np.zeros((n,5))
            self.P = np.broadcast_to(np.diag([R,R,9.,np.pi**2,0.15**2]),(n,5,5)).copy()
            self.heading_ready = np.zeros(n,dtype=bool)
        elif kind in ("ma","median"):
            self.history = np.zeros((3,n,2))
            self.count = np.zeros(n,dtype=int)
            self.cursor = np.zeros(n,dtype=int)
        elif kind not in ("ema","hold","linear","raw"):
            raise ValueError(kind)
        if kind=="linear":
            self.last_t=np.zeros(n); self.prev_t=np.zeros(n);self.prev=np.zeros((n,2));self.count=np.zeros(n,dtype=int)
        self.time=0.; self.initialized=False

    def step(self, z, dt):
        """z[N,2], each missing observation contains NaN. First frame must be observed."""
        ok=np.isfinite(z).all(axis=1)
        if not self.initialized:
            if not ok.all(): raise ValueError("First observations must be present")
            self.pos=z.copy(); self.initialized=True
            if self.kind in ("cv","ca"): self.s[:,:,0]=z
            if self.kind=="ekf": self.s[:,:2]=z
            if self.kind in ("ma","median"): self.history[:]=z;self.count[:]=1;self.cursor[:]=1
            if self.kind=="linear":self.count[:]=1
            return self.pos.copy()
        self.time+=dt
        k=self.kind
        if k=="raw": return z.copy()
        if k=="hold":self.pos[ok]=z[ok]
        if k=="ema":self.pos[ok]=0.5*self.pos[ok]+0.5*z[ok]
        if k=="linear":
            out=self.pos.copy()
            valid=(~ok)&(self.count>=2)&(self.last_t>self.prev_t)
            out[valid]+= (self.pos[valid]-self.prev[valid])*((self.time-self.last_t[valid])/(self.last_t[valid]-self.prev_t[valid]))[:,None]
            self.prev[ok]=self.pos[ok];self.prev_t[ok]=self.last_t[ok];self.pos[ok]=z[ok];self.last_t[ok]=self.time;self.count[ok]+=1
            out[ok]=z[ok];return out
        if k in ("ma","median"):
            idx=np.flatnonzero(ok); self.history[self.cursor[idx],idx]=z[idx];self.cursor[idx]=(self.cursor[idx]+1)%3;self.count[idx]=np.minimum(self.count[idx]+1,3)
            for count in (1,2,3):
                ids=idx[self.count[idx]==count]
                if len(ids):self.pos[ids]=(np.mean if k=="ma" else np.median)(self.history[:count,ids],axis=0)
        if k in ("cv","ca"):
            if k=="cv":
                F=np.array([[1.,dt],[0,1.]])
                g=np.array([dt**2/2,dt]); Q=np.outer(g,g)*0.55**2
            else:
                F=np.array([[1.,dt,dt*dt/2],[0,1.,dt],[0,0,1.]])
                g=np.array([dt**3/6,dt**2/2,dt]); Q=np.outer(g,g)*0.35**2
            self.s=self.s@F.T; self.P=F@self.P@F.T+Q
            p=self.P[ok];gain=p[:,:,:,0]/(p[:,:,0,0]+R)[:,:,None]
            self.s[ok]+=gain*(z[ok]-self.s[ok,:,0])[:,:,None]
            self.P[ok]=p-gain[:,:,:,None]*p[:,:,0:1,:]
            self.pos=self.s[:,:,0].copy()
        if k=="ekf":
            # Nonlinear midpoint coordinated-turn approximation and analytic Jacobian.
            boot=ok & ~self.heading_ready
            if boot.any():
                delta=z[boot]-self.s[boot,:2]
                self.s[boot,2]=np.maximum(0,np.linalg.norm(delta,axis=1)/dt)
                self.s[boot,3]=np.arctan2(delta[:,1],delta[:,0])
                self.heading_ready[boot]=True
            v=self.s[:,2]; phi=self.s[:,3]+0.5*self.s[:,4]*dt
            c=np.cos(phi);s=np.sin(phi)
            F=np.broadcast_to(np.eye(5),(self.n,5,5)).copy()
            F[:,0,2]=dt*c;F[:,1,2]=dt*s
            F[:,0,3]=-v*dt*s;F[:,1,3]=v*dt*c
            F[:,0,4]=-v*dt*dt*s/2;F[:,1,4]=v*dt*dt*c/2;F[:,3,4]=dt
            self.s[:,0]+=v*dt*c;self.s[:,1]+=v*dt*s;self.s[:,3]+=self.s[:,4]*dt
            # Speed & yaw-rate process uncertainties; modest independent position noise.
            Q=np.diag([0.5*dt**2,0.5*dt**2,0.8*dt,0.007*dt,0.012*dt])
            self.P=F@self.P@F.transpose(0,2,1)+Q
            p=self.P[ok];S=p[:,:2,:2]+np.eye(2)*R
            # analytic 2x2 inverse, avoids general batched linalg overhead
            det=S[:,0,0]*S[:,1,1]-S[:,0,1]*S[:,1,0]
            inv=np.empty_like(S);inv[:,0,0]=S[:,1,1]/det;inv[:,1,1]=S[:,0,0]/det;inv[:,0,1]=-S[:,0,1]/det;inv[:,1,0]=-S[:,1,0]/det
            G=p[:,:,:2]@inv
            self.s[ok]+=(G@(z[ok]-self.s[ok,:2])[:,:,None])[:,:,0]
            self.P[ok]=p-G@p[:,:2,:]
            neg=self.s[:,2]<0;self.s[neg,2]*=-1;self.s[neg,3]+=np.pi
            self.s[:,3]=(self.s[:,3]+np.pi)%(2*np.pi)-np.pi
            self.pos=self.s[:,:2].copy()
        return self.pos.copy()

    def arrays(self):
        return sum(x.nbytes for x in vars(self).values() if isinstance(x,np.ndarray))
