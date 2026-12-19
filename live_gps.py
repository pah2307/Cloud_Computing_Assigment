"""Route simulation and per-vehicle constant-velocity Kalman filtering."""

from bisect import bisect_right
from dataclasses import dataclass
import itertools
import math
import random
import time


@dataclass(frozen=True)
class RoadPath:
    points: tuple
    distances: tuple
    duration_s: int

    @classmethod
    def from_feature(cls, feature):
        points = tuple((lat * 1e6, lon * 1e6) for lon, lat in feature["geometry"]["coordinates"])
        scale = math.cos(math.radians(points[0][0] / 1e6))
        lengths = (math.hypot(b[0] - a[0], (b[1] - a[1]) * scale)
                   for a, b in itertools.pairwise(points))
        distances = tuple(itertools.accumulate(lengths, initial=0))
        return cls(points, distances, feature["properties"]["duration_minutes"] * 60)

    def position(self, progress):
        if progress >= 1:
            return self.points[-1]
        distance = progress * self.distances[-1]
        i = bisect_right(self.distances, distance) - 1
        fraction = (distance - self.distances[i]) / (self.distances[i + 1] - self.distances[i])
        return tuple(a + (b - a) * fraction for a, b in zip(self.points[i], self.points[i + 1]))

    def progress_at(self, seq, initial_progress, interval_s):
        return min(1, initial_progress + (seq - 1) * interval_s / self.duration_s)


def sample(vehicle, seq, captured_ms, routes, interval_s):
    initial_progress, road = routes[vehicle - 1]
    if road is None:
        return [vehicle, seq, captured_ms, None, None]
    progress = road.progress_at(seq, initial_progress, interval_s)
    lat, lon = road.position(progress)
    if (seq == 1 and initial_progress == 0) or progress == 1:
        return [vehicle, seq, captured_ms, round(lat), round(lon)]
    if 12 <= (seq + vehicle % 7) % 27 <= 16:
        return [vehicle, seq, captured_ms, None, None]
    noise = random.Random((vehicle << 32) + seq)
    return [vehicle, seq, captured_ms, round(lat + noise.gauss(0, 135)),
            round(lon + noise.gauss(0, 135))]


@dataclass(frozen=True)
class Axis:
    position: float
    velocity: float = 0
    p00: float = 135 ** 2
    p01: float = 0
    p11: float = 30 ** 2

    def step(self, measurement, dt):
        # F = [[1, dt], [0, 1]], H = [1, 0]. Q models acceleration noise.
        acceleration_variance = 0.65 ** 2
        position = self.position + dt * self.velocity
        p00 = self.p00 + 2 * dt * self.p01 + dt ** 2 * self.p11 + dt ** 4 / 4 * acceleration_variance
        p01 = self.p01 + dt * self.p11 + dt ** 3 / 2 * acceleration_variance
        p11 = self.p11 + dt ** 2 * acceleration_variance
        if measurement is None:
            return Axis(position, self.velocity, p00, p01, p11)
        innovation = measurement - position
        innovation_variance = p00 + 135 ** 2
        k0, k1 = p00 / innovation_variance, p01 / innovation_variance
        return Axis(position + k0 * innovation, self.velocity + k1 * innovation,
                    (1 - k0) * p00, (1 - k0) * p01, p11 - k1 * p01)


@dataclass(frozen=True)
class Track:
    seq: int
    stamp: int
    lat: Axis | None
    lon: Axis | None
    observed: bool = False

    def advance(self, seq, stamp, lat, lon):
        if self.lat is None:
            if lat is not None:
                return Track(seq, stamp, Axis(lat), Axis(lon), observed=True)
            return Track(seq, stamp, None, None)
        dt = (stamp - self.stamp) / 1000
        if dt <= 0:
            raise ValueError("Thời điểm đo phải tăng theo thứ tự mẫu")
        return Track(seq, stamp, self.lat.step(lat, dt), self.lon.step(lon, dt), observed=lat is not None)


def now_ms():
    return time.time_ns() // 1_000_000


@dataclass(frozen=True)
class DynamicRoad:
    """Stress-demo path with station dwell, acceleration, braking; geometry turns remain.
    Not the service-day timetable: journey durations can grow due to stops.
    """
    road: RoadPath

    @property
    def duration_s(self):
        return self.road.duration_s

    def position(self, progress):
        return self.road.position(progress)

    def progress_at(self, seq, initial_progress, interval_s):
        elapsed=max(0,(seq-1)*interval_s)
        length=self.road.distances[-1]*0.11119508
        if length<=0:return 1.
        cap=max(5.,min(9.5,length/self.duration_s))
        accel=1.;brake=1.25
        def integral(t):
            a=max(0,min(t-8,cap/accel))
            cruise=max(0,min(t,44)-(8+cap/accel))
            b=max(0,min(t-44,cap/brake))
            return 0.5*accel*a*a+cap*cruise+cap*b-0.5*brake*b*b
        cycles,phase=divmod(elapsed,60)
        distance=cycles*integral(60)+integral(phase)
        return min(1,initial_progress+distance/length)


class StationRoad:
    """Experimental actual published stop geometry, synthetic acceleration/dwell.
    Project only stops within 100m of path; deduplicate projected stops <20m apart.
    Travel profile uses 1m/s² accel, 1.25m/s² brake, 8s dwell.
    """
    def __init__(self, road, stops):
        import numpy as np
        self.road=road
        xy=np.asarray(road.points,float);cos=math.cos(math.radians(xy[0,0]/1e6))
        xy[:,1]*=cos
        a=xy[:-1];delta=xy[1:]-a;length2=np.sum(delta*delta,axis=1)
        projected=[0.,float(road.distances[-1])*.11119508]
        for lat,lon in stops:
            if lat is None or lon is None:continue
            q=np.array([lat*1e6,lon*1e6*cos]);u=np.clip(np.sum((q-a)*delta,axis=1)/np.maximum(length2,1e-12),0,1)
            pos=a+u[:,None]*delta;err=np.linalg.norm(pos-q,axis=1)
            ix=int(np.argmin(err))
            if err[ix]*.11119508<=100:
                projected.append((road.distances[ix]+u[ix]*(road.distances[ix+1]-road.distances[ix]))*.11119508)
        self.length=projected[1];self.stops=[0.]
        for d in sorted(projected[2:]):
            if d-self.stops[-1]>=20 and self.length-d>=20:self.stops.append(d)
        if self.length>self.stops[-1]:self.stops.append(self.length)
        self.cap=max(5.,min(9.5,self.length/max(road.duration_s,1)))
        self.parts=[];self.ends=[];t=0.
        for left,right in zip(self.stops,self.stops[1:]):
            d=right-left;v=min(self.cap,math.sqrt(2*d/(1/1.+1/1.25)));ta=v/1.;tb=v/1.25;da=.5*v*ta;db=.5*v*tb;tc=max(0,(d-da-db)/v)
            self.parts.append((t,left,right,v,ta,tc,tb,da))
            t+=8+ta+tc+tb;self.ends.append(t)
        self.duration_s=max(t,1.)
    def position(self,p):return self.road.position(p)
    def progress_at(self,seq,initial_progress,interval_s):
        t=initial_progress*self.duration_s+max(0,(seq-1)*interval_s)
        if t>=self.duration_s or not self.parts:return 1.
        ix=bisect_right(self.ends,t)
        start,left,right,v,ta,tc,tb,da=self.parts[ix];u=t-start-8.
        if u<=0:d=0.
        elif u<=ta:d=.5*u*u
        elif u<=ta+tc:d=da+v*(u-ta)
        else:
            b=min(tb,u-ta-tc);d=da+v*tc+v*b-.5*1.25*b*b
        return min(1.,(min(right,left+d))/self.length)
