"""Write a watertight ASCII STL cube — a minimal valid solid for meshing tests."""
import sys

def write_box_stl(path: str, size: float = 0.1, name: str = "model"):
    h = size / 2.0
    v = [(-h,-h,-h),(h,-h,-h),(h,h,-h),(-h,h,-h),(-h,-h,h),(h,-h,h),(h,h,h),(-h,h,h)]
    quads = [ (0,1,2,3,(0,0,-1)), (4,7,6,5,(0,0,1)), (0,4,5,1,(0,-1,0)),
              (1,5,6,2,(1,0,0)),  (2,6,7,3,(0,1,0)), (3,7,4,0,(-1,0,0)) ]
    tris = []
    for a,b,c,d,n in quads:
        tris.append((v[a],v[b],v[c],n)); tris.append((v[a],v[c],v[d],n))
    with open(path, "w") as f:
        f.write(f"solid {name}\n")
        for p1,p2,p3,n in tris:
            f.write(f"  facet normal {n[0]} {n[1]} {n[2]}\n    outer loop\n")
            for p in (p1,p2,p3):
                f.write(f"      vertex {p[0]} {p[1]} {p[2]}\n")
            f.write("    endloop\n  endfacet\n")
        f.write(f"endsolid {name}\n")

if __name__ == "__main__":
    write_box_stl(sys.argv[1] if len(sys.argv) > 1 else "watertight_box.stl")
