import pefile, struct, os
from unicorn import Uc, UC_ARCH_X86, UC_MODE_32, UC_HOOK_CODE
from unicorn.x86_const import *

PATH=os.path.join(os.path.dirname(os.path.abspath(__file__)),'..','data','sonyhcs.sys')

class DriverEmu:
    def __init__(self):
        self.pe=pefile.PE(PATH)
        self.base=self.pe.OPTIONAL_HEADER.ImageBase
        self.mu=Uc(UC_ARCH_X86, UC_MODE_32)
        lo=0x10000; hi=0x60000
        self.mu.mem_map(lo, hi-lo)
        self.mu.mem_write(self.base, self.pe.header)
        for s in self.pe.sections:
            self.mu.mem_write(self.base+s.VirtualAddress, s.get_data())
        self.stack=0x80000000
        self.mu.mem_map(self.stack-0x20000,0x20000)
        self.ctx=0x200000
        self.mu.mem_map(self.ctx,0x10000)
        # heap
        self.heap=0x700000
        self.mu.mem_map(self.heap,0x4000000)
        self.heap_ptr=self.heap
        self.vc_acq_buf=None
        self.vc_acq_size=0
        # patch IAT entries to stubs and install per-address hooks
        self.stubs={}
        stub_base=0x600000
        self.mu.mem_map(stub_base,0x10000)
        idx=0
        for e in self.pe.DIRECTORY_ENTRY_IMPORT:
            for imp in e.imports:
                stub=stub_base+idx*0x10
                idx+=1
                self.stubs[stub]=(e.dll.decode(),(imp.name or b'').decode())
                self.mu.mem_write(imp.address, struct.pack('<I',stub))
                self.mu.hook_add(UC_HOOK_CODE, self.stub_hook, begin=stub, end=stub)
        self.writes=[]; self.regs_writes=[]; self.ops=[]
        # targeted hooks for driver functions used by control-plane emulation
        for addr, fn in [(0x44729,self.hook_writereg),(0x449ed,self.hook_writeregs),(0x51fd2,self.hook_dbgprint)]:
            self.mu.hook_add(UC_HOOK_CODE, fn, begin=addr, end=addr)
        self.verbose_stubs=False
        self.last_error=None

    def u32(self,a): return struct.unpack('<I', self.mu.mem_read(a,4))[0]
    def w32(self,a,v): self.mu.mem_write(a, struct.pack('<I', v & 0xffffffff))
    def s32(self,a): return struct.unpack('<i', self.mu.mem_read(a,4))[0]

    def hook_writereg(self, uc, address, size, user):
        esp=uc.reg_read(UC_X86_REG_ESP)
        ret=self.u32(esp)
        reg=self.u32(esp+8)&0xffff; val=self.u32(esp+12)&0xff
        self.writes.append((reg,val)); self.ops.append(('W',reg,val))
        uc.reg_write(UC_X86_REG_EAX,0)
        uc.reg_write(UC_X86_REG_ESP,esp+4+12)
        uc.reg_write(UC_X86_REG_EIP,ret)

    def hook_writeregs(self, uc, address, size, user):
        esp=uc.reg_read(UC_X86_REG_ESP)
        ret=self.u32(esp)
        reg=self.u32(esp+8)&0xffff; buf=self.u32(esp+12); ln=self.u32(esp+16)
        data=bytes(uc.mem_read(buf,ln))
        self.regs_writes.append((reg,ln,data)); self.ops.append(('WR',reg,data))
        uc.reg_write(UC_X86_REG_EAX,0)
        uc.reg_write(UC_X86_REG_ESP,esp+4+16)
        uc.reg_write(UC_X86_REG_EIP,ret)

    def hook_dbgprint(self, uc, address, size, user):
        esp=uc.reg_read(UC_X86_REG_ESP)
        ret=self.u32(esp)
        uc.reg_write(UC_X86_REG_EAX,0)
        uc.reg_write(UC_X86_REG_ESP,esp+4)
        uc.reg_write(UC_X86_REG_EIP,ret)

    def stub_hook(self, uc, address, size, user):
        if address not in self.stubs:
            return
        dll,name=self.stubs[address]
        esp=uc.reg_read(UC_X86_REG_ESP)
        ret=self.u32(esp)
        nargs={'KeDelayExecutionThread':3,'ExAllocatePoolWithTag':3,'ExFreePool':1,
               'KeInitializeEvent':2,'KeInitializeSpinLock':1,'KeSetEvent':3,
               'KeWaitForSingleObject':5,'ExfInterlockedInsertTailList':3,
               'RtlInitUnicodeString':2,'RtlInitAnsiString':2,'memmove':3,
               'DbgPrint':1,'KeQuerySystemTime':1,'ZwCreateFile':11,'ZwClose':1,
               'RtlQueryRegistryValues':5,'ZwReadFile':9,'ZwQueryInformationFile':5,
               'ObReferenceObjectByHandle':5,'RtlAnsiStringToUnicodeString':3,
               'RtlCompareMemory':3,'RtlWriteRegistryValue':5,'sprintf':2,
               'ObfDereferenceObject':1,
               'VC_Alloc':2,'VC_Release':2,'VC_Free':2,'VC_SetStatus':3,
               'VC_GetStatus':2,'VC_ImageFormat':2,'VC_Acquire':3,
               'VC_GetNewImage':2,'VC_GetNewSF':2}.get(name,0)
        retval=0
        if name=='ExAllocatePoolWithTag':
            sz=self.u32(esp+8)
            retval=self.heap_ptr; self.heap_ptr+=((sz+15)//16)*16
        elif name=='VC_Alloc':
            sz=self.u32(esp+8)
            retval=self.heap_ptr; self.heap_ptr+=((sz+15)//16)*16
            if self.verbose_stubs: print('VC_Alloc size',hex(sz),'->',hex(retval))
        elif name=='VC_Acquire':
            sz=self.u32(esp+8); out=self.u32(esp+12)
            if self.vc_acq_buf is None or sz>self.vc_acq_size:
                self.vc_acq_buf=self.heap_ptr
                self.vc_acq_size=((sz+15)//16)*16
                self.heap_ptr+=self.vc_acq_size
            retval=self.vc_acq_buf
            if self.verbose_stubs: print('VC_Acquire size',hex(sz),'->',hex(retval))
            if out: self.w32(out, retval)
        uc.reg_write(UC_X86_REG_EAX, retval)
        uc.reg_write(UC_X86_REG_ESP, esp+4+nargs*4)
        uc.reg_write(UC_X86_REG_EIP, ret)

    def call(self, fn, args):
        esp=self.stack-0x1000
        for a in reversed(args):
            esp-=4; self.w32(esp,a)
        ret=0x5fff0
        esp-=4; self.w32(esp,ret)
        self.mu.reg_write(UC_X86_REG_ESP,esp)
        self.mu.reg_write(UC_X86_REG_EIP,fn)
        self.last_error=None
        try:
            self.mu.emu_start(fn, ret)
        except Exception as e:
            self.last_error = '%s at eip %s' % (e, hex(self.mu.reg_read(UC_X86_REG_EIP)))
        return self.mu.reg_read(UC_X86_REG_EAX)
