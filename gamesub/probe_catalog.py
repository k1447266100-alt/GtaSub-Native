import struct, zlib, mmap, os, math
from pathlib import Path
STREAM_MASK=0x1fffffff

def default_catalog_path():
    env = os.environ.get('GAMESUB_PROBE_CATALOG', '')
    if env:
        return env
    here = Path(__file__).resolve()
    return str(here.parents[2] / 'catalog.vsc')
class Catalog:
    def __init__(self,path):
        self.f=open(path,'rb'); self.mm=mmap.mmap(self.f.fileno(),0,access=mmap.ACCESS_READ)
        self.view=self.mm
        magic=self.view[:8]
        assert magic[:7]==b'VSNAT03', magic
        (self.banks_n,self.slots_n,self.tracks_n,self.blocks_n,self.bytes_n,self.block_size,self.voices_n,self.programs_n)=struct.unpack_from('<8I',self.view,8)
        off=40
        self.banks_off=off; off+=40*self.banks_n
        self.slots_off=off; off+=8*self.slots_n
        self.tracks_off=off; off+=8*self.tracks_n
        self.voices_off=off; off+=8*self.voices_n
        self.programs_off=off; off+=24*self.programs_n
        self.blocks_off=off; off+=4*(self.blocks_n+1)
        self.payload_off=off
        self.block_cache={}
    def bank(self,i):
        return struct.unpack_from('<7IIQ',self.view,self.banks_off+40*i)
    def entry(self,off,i):
        return struct.unpack_from('<II',self.view,off+8*i)
    def lookup(self,off,count,hash,mask):
        lo,hi=0,count
        while lo<hi:
            mid=(lo+hi)//2
            key=self.entry(off,mid)[0]&mask
            if hash==key:
                if (mid and (self.entry(off,mid-1)[0]&mask)==hash) or (mid+1<count and (self.entry(off,mid+1)[0]&mask)==hash):
                    return None
                return self.entry(off,mid)
            if hash<key: hi=mid
            else: lo=mid+1
        return None
    def catalog_track(self,hash):
        e=self.lookup(self.tracks_off,self.tracks_n,hash,0xffffffff)
        return e[1] if e else None
    def catalog_speech(self,voice,stream):
        e=self.lookup(self.voices_off,self.voices_n,voice,0xffffffff)
        if not e or e[1]>=self.banks_n: return None
        b=struct.unpack_from('<8I',self.view,self.banks_off+40*e[1])
        count=b[0]; base=b[7]
        slot=self.lookup(self.slots_off+8*base,count,stream,STREAM_MASK)
        return slot[1] if slot and slot[1]!=0xffffffff else None
    def catalog_stem_addrs(self, stream, sig):
        # programs 按 stream 排序；mode2 的 sig 在 catalog 里固定为 0，
        # 只能用 stream 关联，再交给调用方和当前 station+duration 候选求交集。
        lo,hi=0,self.programs_n
        while lo<hi:
            mid=(lo+hi)//2
            st=struct.unpack_from('<I',self.view,self.programs_off+24*mid)[0]
            if st<stream: lo=mid+1
            else: hi=mid
        addrs=set()
        for i in range(lo,self.programs_n):
            st,sg,dur,station,mode,a=struct.unpack_from('<6I',self.view,self.programs_off+24*i)
            if st!=stream: break
            if mode==2 or sg==sig:
                addrs.add(a)
        return addrs
    def catalog_stem_by_stream(self, stream, sig):
        addrs=self.catalog_stem_addrs(stream, sig)
        return next(iter(addrs)) if len(addrs)==1 else None

    def catalog_stem(self,header):
        if not header or len(header)<14: return None
        if not (header[0]==0x54414441 and header[1]==0xff250001 and header[2]==2 and
                header[3] in (64,72) and (header[11]>>24)==0x48 and (header[13]>>24)==0x55):
            return None
        stream=header[9]&STREAM_MASK
        sig=header[5]^header[7]^header[12]^header[13]
        return self.catalog_stem_by_stream(stream, sig)
    def block_bytes(self,i):
        if i in self.block_cache: return self.block_cache[i]
        offs=[struct.unpack_from('<I',self.view,self.blocks_off+4*k)[0] for k in (i,i+1)]
        raw=self.view[self.payload_off+offs[0]:self.payload_off+offs[1]]
        # 每块前 24 字节头；之后是若干 [uint32 长度][CK + raw deflate] 的 32KB 分片
        p=24; out=bytearray(); prev=b''
        while p+4<=len(raw):
            n=struct.unpack_from('<I',raw,p)[0]; p+=4
            if n<2 or p+n>len(raw) or raw[p:p+2]!=b'CK':
                break
            d=zlib.decompressobj(-15,zdict=prev[-32768:]) if prev else zlib.decompressobj(-15)
            chunk=d.decompress(raw[p+2:p+n])+d.flush()
            p+=n; out+=chunk
            prev=(prev+chunk)[-32768:]
        out=bytes(out)
        self.block_cache[i]=out
        if len(self.block_cache)>12:
            self.block_cache.pop(next(iter(self.block_cache)))
        return out
    def read(self,address):
        block=address//self.block_size; pos=address%self.block_size
        data=self.block_bytes(block)
        kind=data[pos]; count=struct.unpack_from('<H',data,pos+2)[0]
        p=pos+4; cues=[]
        if kind>=8: return None
        for _ in range(count):
            if p+12>len(data): return None
            s,e,zs,os_=struct.unpack_from('<IIHH',data,p); p+=12
            zh=data[p:p+zs]; orig=data[p+zs:p+zs+os_]; p+=zs+os_
            cues.append((s,e,zh.decode('utf-8','replace'),orig.decode('utf-8','replace')))
        return kind,cues