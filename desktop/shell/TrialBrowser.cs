// 仅管模拟副本自己启动的独立浏览器。浏览器会自行换进程，不能只记启动时的 PID。
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Text;

namespace Xinyiju2.Shell
{
    sealed class TrialBrowser : IDisposable
    {
        [StructLayout(LayoutKind.Sequential)]
        struct Limits
        {
            public long ProcessTime, JobTime;
            public uint Flags;
            public UIntPtr MinWorking, MaxWorking;
            public uint Active;
            public UIntPtr Affinity;
            public uint Priority, Scheduling;
            public ulong Read, Write, Other, ReadBytes, WriteBytes, OtherBytes;
            public UIntPtr ProcessMemory, JobMemory, PeakProcess, PeakJob;
        }

        [StructLayout(LayoutKind.Sequential)]
        struct Startup
        {
            public int Size;
            public IntPtr Reserved, Desktop, Title;
            public uint X, Y, Width, Height, Columns, Rows, Fill, Flags;
            public ushort Show, ReservedSize;
            public IntPtr ReservedData, Input, Output, Error;
        }

        [StructLayout(LayoutKind.Sequential)]
        struct Child { public IntPtr Process, Thread; public uint Pid, Tid; }

        [DllImport("kernel32.dll", SetLastError = true)]
        static extern IntPtr CreateJobObject(IntPtr security, string name);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool SetInformationJobObject(IntPtr job, int info, ref Limits limits, int size);
        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        static extern bool CreateProcess(string app, StringBuilder command, IntPtr processSecurity, IntPtr threadSecurity,
            bool inherit, uint flags, IntPtr env, string cwd, ref Startup startup, out Child child);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern uint ResumeThread(IntPtr thread);
        [DllImport("kernel32.dll")]
        static extern bool TerminateProcess(IntPtr process, uint code);
        [DllImport("kernel32.dll")]
        static extern bool CloseHandle(IntPtr handle);

        IntPtr job;

        public TrialBrowser(string executable, string arguments)
        {
            const uint KillOnClose = 0x2000, Suspended = 4;
            job = CreateJobObject(IntPtr.Zero, null);
            if (job == IntPtr.Zero) throw new Win32Exception();
            try
            {
                var limits = new Limits { Flags = KillOnClose };
                if (!SetInformationJobObject(job, 9, ref limits, Marshal.SizeOf(limits))) throw new Win32Exception();
                var start = new Startup { Size = Marshal.SizeOf(typeof(Startup)) };
                var line = new StringBuilder("\"" + executable + "\" " + arguments);
                Child child;
                if (!CreateProcess(executable, line, IntPtr.Zero, IntPtr.Zero, false, Suspended,
                    IntPtr.Zero, null, ref start, out child)) throw new Win32Exception();
                try
                {
                    // 先纳入作业，再允许运行。不能隔离时只撤掉这个尚未运行的子进程。
                    if (!AssignProcessToJobObject(job, child.Process))
                    {
                        var error = new Win32Exception();
                        TerminateProcess(child.Process, 1);
                        throw error;
                    }
                    if (ResumeThread(child.Thread) == uint.MaxValue) throw new Win32Exception();
                }
                finally { CloseHandle(child.Thread); CloseHandle(child.Process); }
            }
            catch { Dispose(); throw; }
        }

        public void Dispose()
        {
            if (job != IntPtr.Zero) { CloseHandle(job); job = IntPtr.Zero; }
        }
    }
}
