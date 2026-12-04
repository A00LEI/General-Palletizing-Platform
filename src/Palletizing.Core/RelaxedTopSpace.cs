using System;
using System.Collections.Generic;

namespace Palletizing.Core;

// Exact overlapping empty-cuboid cover, NOT a disjoint partition or a 3D layout generator.
// Every empty axis-aligned cuboid remains contained in some cover member after each subtraction.
// Failure to fit even one remaining carton is therefore a necessary geometric impossibility.
internal sealed class RelaxedTopSpace
{
    internal readonly struct Cuboid
    {
        internal readonly int X, Y, Z, Right, Back, Top;
        internal Cuboid(int x,int y,int z,int right,int back,int top)
        { X=x;Y=y;Z=z;Right=right;Back=back;Top=top; }
        internal bool Intersects(Cuboid b) => X<b.Right&&Right>b.X&&Y<b.Back&&Back>b.Y&&Z<b.Top&&Top>b.Z;
        internal bool Contains(Cuboid b) => X<=b.X&&Y<=b.Y&&Z<=b.Z&&Right>=b.Right&&Back>=b.Back&&Top>=b.Top;
        internal bool Fits(int l,int w,int h) => Top-Z>=h &&
            (Right-X>=l&&Back-Y>=w || Right-X>=w&&Back-Y>=l);
        internal static Cuboid Box(BoxPlacement b)
        {var r=TopLayerMerger.Footprint(b);return new Cuboid(r.X,r.Y,b.Z-b.Height,r.Right,r.Top,b.Z);}
    }
    internal readonly IReadOnlyList<Cuboid> Spaces;
    private RelaxedTopSpace(List<Cuboid> spaces) { Spaces=spaces; }
    internal static RelaxedTopSpace Full(PalletSpecification pallet,int baseZ) => new RelaxedTopSpace(
        new List<Cuboid>{new Cuboid(0,0,baseZ,pallet.Length,pallet.Width,pallet.MaxStackHeight)});

    internal RelaxedTopSpace? Subtract(BoxPlacement box,Func<bool> stop)
    {
        if(box.Length<=0||box.Width<=0||box.Height<=0||stop())return null;
        var obstacle=Cuboid.Box(box);var next=new List<Cuboid>();
        foreach(var s in Spaces)
        {
            if(stop())return null;
            if(!s.Intersects(obstacle)){next.Add(s);continue;}
            // All six FULL cross-section slabs overlap. A disjoint six-piece partition would lose
            // cartons spanning its artificial seams and is not a sound fit impossibility test.
            if(s.X<obstacle.X)next.Add(new Cuboid(s.X,s.Y,s.Z,obstacle.X,s.Back,s.Top));
            if(s.Right>obstacle.Right)next.Add(new Cuboid(obstacle.Right,s.Y,s.Z,s.Right,s.Back,s.Top));
            if(s.Y<obstacle.Y)next.Add(new Cuboid(s.X,s.Y,s.Z,s.Right,obstacle.Y,s.Top));
            if(s.Back>obstacle.Back)next.Add(new Cuboid(s.X,obstacle.Back,s.Z,s.Right,s.Back,s.Top));
            if(s.Z<obstacle.Z)next.Add(new Cuboid(s.X,s.Y,s.Z,s.Right,s.Back,obstacle.Z));
            if(s.Top>obstacle.Top)next.Add(new Cuboid(s.X,s.Y,obstacle.Top,s.Right,s.Back,s.Top));
        }
        // Removing contained spaces preserves the full cover; equal spaces keep the first.
        var keep=new List<Cuboid>();
        for(var i=0;i<next.Count;i++)
        {
            if(stop())return null;var contained=false;
            for(var j=0;j<next.Count;j++)
            {
                if((j&255)==0&&stop())return null;
                if(i!=j&&next[j].Contains(next[i])&&(j<i||!next[i].Contains(next[j])))
                {contained=true;break;}
            }
            if(!contained)keep.Add(next[i]);
        }
        return new RelaxedTopSpace(keep);
    }

    // null means cancelled/invalid, not proven failure. Ignores support, clearance and all future boxes.
    internal bool? CanFitRemaining(IReadOnlyList<BoxPlacement> ordered,int index,Func<bool> stop)
    {
        for(var i=index;i<ordered.Count;i++)
        {
            var b=ordered[i];if(stop()||b.Length<=0||b.Width<=0||b.Height<=0)return null;
            var fits=false;
            foreach(var s in Spaces)
            {if(stop())return null;if(s.Fits(b.Length,b.Width,b.Height)){fits=true;break;}}
            if(!fits)return stop() ? (bool?)null : false;
        }
        return stop() ? (bool?)null : true;
    }
}
