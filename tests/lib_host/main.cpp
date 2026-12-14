// Test program for the loopback test of the NexLogMonitor lib (tests/test_lib_loopback.py).
//
// Built on the host with g++ from the UNCHANGED lib sources (lib/NexLogMonitor: Log.cpp,
// LogOutInterface.cpp, LogOut_ESP32.cpp) plus the stubs in stubs/ (Arduino.h,
// esp_system.h, SoftwareSerial.h), defines __ESP32__ and __LOG_LEVEL_DEBUG (a second
// build also NEXLOG_PROJECT_ID: the boot marker then ends with " project=<id>"). Writes a
// deterministic sequence of log lines as raw bytes to stdout; millis() is set before
// each step. The expected lines are listed in tests/test_lib_loopback.py (EXPECTED) -
// change both together. Compile from this directory so that __FILE__ is "main.cpp".
//
// Optional argument: the esp_reset_reason_t value as a number (default 1 = ESP_RST_POWERON).

#include <stdio.h>
#include <stdlib.h>

#ifdef _WIN32
    #include <fcntl.h>
    #include <io.h>
#endif

#include <Log/Log.h>
#include <esp_system.h>

static void at(unsigned long ms)
{
    hostSetMillis(ms);
}

static void runSequence()
{
    // no output device yet: the lib writes nothing
    at(1);
    Log::info << "lost before setGlobalOutputDev" << Log::endd;

    // first call with a device writes the boot marker (info channel), later calls none
    at(5);
    Serial.begin(115200);
    Log::setGlobalOutputDev(&Serial);
    Log::setGlobalOutputDev(&Serial);

    // one line per channel
    at(100); Log::debug << "debug line" << Log::endd;
    at(200); Log::info << "info line" << Log::endd;
    at(300); Log::warn << "warn line" << Log::endd;
    at(400); Log::error << "error line" << Log::endd;

    // one line from several fragments: time stamp of the first fragment
    at(500); Log::info << "Initializing ... ";
    at(510); Log::info << "done";
    at(520); Log::info << Log::endd;

    // another channel interrupts an open line: the open line is ended,
    // the interrupted channel continues with a new time stamp
    at(600); Log::info << "connecting";
    at(610); Log::warn << "interrupt" << Log::endd;
    at(620); Log::info << "resumed" << Log::endd;

    // macro appends function, file and line
    at(700); LOG_ERROR("macro failed");

    // number types (uint8_t and bool are promoted to int)
    at(800);
    Log::debug << "numbers " << 42 << ' ' << -7 << ' ' << 123456L << ' ' << 4000000000UL << ' '
               << -9000000000LL << ' ' << 18000000000000000000ULL << ' ' << 3.14159f << ' ' << -2.5
               << ' ' << 7u << ' ' << (uint8_t)255 << ' ' << true << Log::endd;

    // empty log line: color, time stamp, line end
    at(900); Log::warn << Log::endd;

    // a nullptr text writes nothing
    at(1000); Log::info << (const char*)nullptr << "after nullptr" << Log::endd;

    // plain Serial output has no lib format
    at(1100); Serial.println("plain Serial.println");

    at(1200); Log::info << String("String object") << Log::endd;

    // largest millis() value
    at(4294967295UL); Log::error << "max millis" << Log::endd;
}

int main(int argc, char** argv)
{
#ifdef _WIN32
    _setmode(_fileno(stdout), _O_BINARY);   // raw bytes, no "\n" -> "\r\n"
#endif
    if (argc > 1)
        hostSetResetReason((esp_reset_reason_t)atoi(argv[1]));
    runSequence();
    fflush(stdout);
    return 0;
}
