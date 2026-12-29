/* A fixed, relocatable GUI entry point for the embedded CPython distribution.
 * It never forwards a user's command line. Only the diagnostic switch is recognized.
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>

static int fail(void) {
    MessageBoxW(NULL, L"Не удалось запустить Байт. Распакуйте ZIP целиком и проверьте папку runtime.",
                L"Байт", MB_OK | MB_ICONERROR);
    return 1;
}

int WINAPI wWinMain(HINSTANCE current, HINSTANCE previous, PWSTR args, int show) {
    static wchar_t executable[32768];
    static wchar_t workdir[32768];
    const wchar_t suffix[] = L"runtime\\pythonw.exe";
    DWORD count = GetModuleFileNameW(NULL, executable, 32768);
    if (!count || count >= 32768) return fail();
    wchar_t *base = wcsrchr(executable, L'\\');
    if (!base || (base + 1 - executable) + ARRAYSIZE(suffix) > 32768) return fail();
    wcscpy(base + 1, suffix);
    wcscpy(workdir, executable);
    *wcsrchr(workdir, L'\\') = 0;
    BOOL check = wcscmp(args, L"--check") == 0;
    wchar_t normal[] = L"pythonw.exe -I -B -m byte";
    wchar_t test[] = L"pythonw.exe -I -B -m byte --check";
    STARTUPINFOW startup = {0};
    PROCESS_INFORMATION process = {0};
    startup.cb = sizeof(startup);
    if (!CreateProcessW(executable, check ? test : normal, NULL, NULL, FALSE, 0,
                        NULL, workdir, &startup, &process)) return fail();
    CloseHandle(process.hThread);
    DWORD code = 0;
    // Show an actionable error even if the Python runtime fails during initial import.
    if (WaitForSingleObject(process.hProcess, check ? INFINITE : 2500) == WAIT_OBJECT_0)
        GetExitCodeProcess(process.hProcess, &code);
    CloseHandle(process.hProcess);
    return code && !check ? fail() : (int)code;
}
