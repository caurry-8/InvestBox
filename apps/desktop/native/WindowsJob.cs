using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Text;

// Windows 10+ JOB_LIST assigns the Job atomically during process creation.
// No process-name/PID-wide termination and no suspend/assign race.
public sealed class InvestBoxJob : IDisposable
{
    [StructLayout(LayoutKind.Sequential)] struct Security { public int Length; public IntPtr Descriptor; public int Inherit; }
    [StructLayout(LayoutKind.Sequential)] struct Startup {
        public int Size; public IntPtr Reserved, Desktop, Title;
        public int X, Y, XSize, YSize, XChars, YChars, Fill, Flags;
        public short Show, ReservedSize; public IntPtr ReservedBytes, Input, Output, Error;
    }
    [StructLayout(LayoutKind.Sequential)] struct StartupEx { public Startup Info; public IntPtr Attributes; }
    [StructLayout(LayoutKind.Sequential)] struct ProcessInfo { public IntPtr Process, Thread; public uint Pid, Tid; }
    [StructLayout(LayoutKind.Sequential)] struct BasicLimits {
        public long ProcessTime, JobTime; public uint Flags;
        public UIntPtr MinWorking, MaxWorking; public uint ActiveLimit; public UIntPtr Affinity; public uint Priority, Scheduling;
    }
    [StructLayout(LayoutKind.Sequential)] struct IoCounters { public ulong ReadOps, WriteOps, OtherOps, ReadBytes, WriteBytes, OtherBytes; }
    [StructLayout(LayoutKind.Sequential)] struct Limits {
        public BasicLimits Basic; public IoCounters Io;
        public UIntPtr ProcessMemory, JobMemory, PeakProcessMemory, PeakJobMemory;
    }
    [DllImport("kernel32.dll", SetLastError=true)] static extern IntPtr CreateJobObject(IntPtr security, string name);
    [DllImport("kernel32.dll", SetLastError=true)] static extern bool SetInformationJobObject(IntPtr job, int kind, ref Limits limits, int size);
    [DllImport("kernel32.dll", SetLastError=true)] static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern IntPtr CreateFile(string path, uint access, uint share, ref Security security, uint creation, uint flags, IntPtr template);
    [DllImport("kernel32.dll", SetLastError=true)] static extern bool InitializeProcThreadAttributeList(IntPtr list, int count, int flags, ref IntPtr size);
    [DllImport("kernel32.dll", SetLastError=true)] static extern bool UpdateProcThreadAttribute(IntPtr list, uint flags, IntPtr attribute, IntPtr value, IntPtr size, IntPtr previous, IntPtr returned);
    [DllImport("kernel32.dll")] static extern void DeleteProcThreadAttributeList(IntPtr list);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern bool CreateProcess(string app, StringBuilder command, IntPtr processSecurity, IntPtr threadSecurity, bool inherit, uint flags, IntPtr env, string cwd, ref StartupEx startup, out ProcessInfo process);
    [DllImport("kernel32.dll", SetLastError=true)] static extern uint WaitForSingleObject(IntPtr handle, uint timeout);
    [DllImport("kernel32.dll", SetLastError=true)] static extern bool CreatePipe(out IntPtr read, out IntPtr write, ref Security security, uint size);
    [DllImport("kernel32.dll", SetLastError=true)] static extern bool SetHandleInformation(IntPtr handle, uint mask, uint flags);
    [DllImport("kernel32.dll", SetLastError=true)] static extern bool WriteFile(IntPtr handle, byte[] data, uint size, out uint written, IntPtr overlapped);
    IntPtr job, processHandle;

    static void Check(bool success) { if (!success) throw new Win32Exception(Marshal.GetLastWin32Error()); }
    static string Quote(string value) {
        // CommandLineToArgvW quoting, including embedded quotes/trailing backslashes.
        var result = new StringBuilder("\""); int slashes = 0;
        foreach (char c in value) {
            if (c == '\\') { slashes++; continue; }
            if (c == '"') { result.Append('\\', slashes * 2 + 1); result.Append(c); }
            else { result.Append('\\', slashes); result.Append(c); }
            slashes = 0;
        }
        result.Append('\\', slashes * 2); result.Append('"'); return result.ToString();
    }
    public InvestBoxJob(string executable, string[] args, string cwd, string log) : this(executable, args, cwd, log, null) {}
    public InvestBoxJob(string executable, string[] args, string cwd, string log, string stdinData) {
        IntPtr output = IntPtr.Zero, input = IntPtr.Zero, attributes = IntPtr.Zero;
        IntPtr inputWriter = IntPtr.Zero;
        IntPtr jobValue = IntPtr.Zero, handles = IntPtr.Zero;
        bool initialized = false;
        try {
            job = CreateJobObject(IntPtr.Zero, null);
            Check(job != IntPtr.Zero);
            var limits = new Limits(); limits.Basic.Flags = 0x2000; // KILL_ON_JOB_CLOSE
            Check(SetInformationJobObject(job, 9, ref limits, Marshal.SizeOf(typeof(Limits))));
            var security = new Security { Length = Marshal.SizeOf(typeof(Security)), Inherit = 1 };
            output = CreateFile(log, 0x40000000, 3, ref security, 2, 0x80, IntPtr.Zero);
            Check(output != new IntPtr(-1));
            if (stdinData == null) {
                input = CreateFile("NUL", 0x80000000, 3, ref security, 3, 0x80, IntPtr.Zero);
                Check(input != new IntPtr(-1));
            } else {
                if (Encoding.UTF8.GetByteCount(stdinData) > 512) throw new ArgumentException("Input too large");
                Check(CreatePipe(out input, out inputWriter, ref security, 0));
                Check(SetHandleInformation(inputWriter, 1, 0));
            }
            IntPtr size = IntPtr.Zero;
            InitializeProcThreadAttributeList(IntPtr.Zero, 2, 0, ref size);
            attributes = Marshal.AllocHGlobal(size);
            Check(InitializeProcThreadAttributeList(attributes, 2, 0, ref size)); initialized = true;
            jobValue = Marshal.AllocHGlobal(IntPtr.Size); Marshal.WriteIntPtr(jobValue, job);
            Check(UpdateProcThreadAttribute(attributes, 0, new IntPtr(0x2000D), jobValue, new IntPtr(IntPtr.Size), IntPtr.Zero, IntPtr.Zero));
            // Only service log/NUL handles inherit. Never leak the job handle or parent stdin pipe.
            handles = Marshal.AllocHGlobal(IntPtr.Size * 2);
            Marshal.WriteIntPtr(handles, input); Marshal.WriteIntPtr(handles, IntPtr.Size, output);
            Check(UpdateProcThreadAttribute(attributes, 0, new IntPtr(0x20002), handles, new IntPtr(IntPtr.Size * 2), IntPtr.Zero, IntPtr.Zero));
            var startup = new StartupEx { Attributes = attributes };
            startup.Info.Size = Marshal.SizeOf(typeof(StartupEx)); startup.Info.Flags = 0x100;
            startup.Info.Input = input; startup.Info.Output = output; startup.Info.Error = output;
            var command = new StringBuilder(Quote(executable));
            foreach (string arg in args) { command.Append(' '); command.Append(Quote(arg)); }
            ProcessInfo process;
            Check(CreateProcess(executable, command, IntPtr.Zero, IntPtr.Zero, true, 0x08080000, IntPtr.Zero, cwd, ref startup, out process));
            processHandle = process.Process; CloseHandle(process.Thread);
            if (inputWriter != IntPtr.Zero) {
                byte[] bytes = Encoding.UTF8.GetBytes(stdinData);
                uint written;
                Check(WriteFile(inputWriter, bytes, (uint)bytes.Length, out written, IntPtr.Zero));
                Check(written == bytes.Length);
                Array.Clear(bytes, 0, bytes.Length);
            }
        } catch { Dispose(); throw; }
        finally {
            if (initialized) DeleteProcThreadAttributeList(attributes);
            if (attributes != IntPtr.Zero) Marshal.FreeHGlobal(attributes);
            if (jobValue != IntPtr.Zero) Marshal.FreeHGlobal(jobValue);
            if (handles != IntPtr.Zero) Marshal.FreeHGlobal(handles);
            if (output != IntPtr.Zero && output != new IntPtr(-1)) CloseHandle(output);
            if (input != IntPtr.Zero && input != new IntPtr(-1)) CloseHandle(input);
            if (inputWriter != IntPtr.Zero) CloseHandle(inputWriter);
        }
    }
    // Console.In.ReadLineAsync can block synchronously on Windows PowerShell/.NET Framework.
    // Use a dedicated background task so finite update workers can finish while owner stdin stays open.
    public static System.Threading.Tasks.Task WatchOwnerInput() {
        return System.Threading.Tasks.Task.Factory.StartNew(
            () => { Console.In.ReadLine(); }, System.Threading.Tasks.TaskCreationOptions.LongRunning);
    }
    public bool HasExited { get { return WaitForSingleObject(processHandle, 0) == 0; } }
    public void Dispose() {
        if (job != IntPtr.Zero) { CloseHandle(job); job = IntPtr.Zero; }
        if (processHandle != IntPtr.Zero) { CloseHandle(processHandle); processHandle = IntPtr.Zero; }
    }
}
