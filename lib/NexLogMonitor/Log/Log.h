//
// Created by Nexxy on 18.06.2021.
// credits to goto (c) 2013
//

#ifndef Log_H_
#define Log_H_

/*
 * Logger.h
 *
 *  Created on: 08.09.2013
 *      Author: goto
 */
#if defined(__ARDUINO__) || defined(__ESP32__)
    #include <Arduino.h>
#endif

#include <string.h>
#include <time.h>
#include <SoftwareSerial.h>

#include "LogTypes.h"
#include "LogOutInterface.h"


#define LOG_ERROR(_text) Log::error  << _text  << " in func: " << __FUNCTION__ << " in " << __FILE__<< ":" << __LINE__ << Log::endd
#define LOG_DEBUG(_text) Log::debug  << _text  << " in func: " << __FUNCTION__ << " in " << __FILE__<< ":" << __LINE__ << Log::endd
#define LOG_WARN(_text)  Log::warn   << _text  << " in func: " << __FUNCTION__ << " in " << __FILE__<< ":" << __LINE__ << Log::endd
#define LOG_INFO(_text)  Log::info   << _text  << " in func: " << __FUNCTION__ << " in " << __FILE__<< ":" << __LINE__ << Log::endd

namespace Log {

    // line terminator: "info << ... << endd;" ends the current log line
    // (a "\r\n" inside the text is plain text and does not end the line)
    struct EndLine {};
    constexpr EndLine endd{};

    class Logger
    {
    private:
        // set the right logEnvironment for your Project
        #ifdef __LOG_ENVIRONMENT_WINDOWS
            LogWindowsConsole logEnvironment;
        #elif defined __LOG_ENVIRONMENT_ANSI
            LogAnsiConsole logEnvironment;
        #elif defined __LOG_ENVIRONMETN_UART_ARDUINO
            LogUartConsole logEnvironment;
        #endif



        LogOutInterface* outputDev;
        bool ownsOutputDev;     // true only if outputDev was created by this Logger

        ///////// Vars **************************************************************
        Log::logType type;
        bool nextMessageToHtml;
        const char* logFileName;
        const char* cssFileName;
        String replaceMe;

        ///////// Funcs **************************************************************
        bool enabled() const;           // level filter + output device set
        void beginLine();               // closes a foreign open line, starts our own
        void write(const char*);        // writes one fragment directly to the device
        void setColorPerType();
        String getLogLevel();
        String getType();
        String getTime();

        #ifdef __HTML_LOG
            void logToHTML(String);
            void addMessageToFile(String);
            void writeFile(String,const char*);
            String createHtmlHeader();
            String createCSS();
            String getTypeForHtml();
        #endif


    public:

        Logger(Log::logType);
        virtual ~Logger();

        // may own its raw pointer outputDev (see ownsOutputDev) -> not copyable
        Logger(const Logger&) = delete;
        Logger& operator=(const Logger&) = delete;

        Logger& operator<<(const char*);
        Logger& operator<<(char);
        Logger& operator<<(int);
        Logger& operator<<(unsigned int);
        Logger& operator<<(long);
        Logger& operator<<(unsigned long);
        Logger& operator<<(long long);
        Logger& operator<<(unsigned long long);
        Logger& operator<<(float);
        Logger& operator<<(double);
        Logger& operator<<(const String&);
        Logger& operator<<(tm&);
        Logger& operator<<(EndLine);    // ends the line (also as first element)


        // Frees a previously owned device; the passed device is NOT owned
        // (caller keeps ownership and must keep it alive). nullptr disables output.
        void setOutputDev(LogOutInterface*);
        ///* THIS section is only added for ARDUINO Boards
        #if defined(__ARDUINO__) || defined(__ESP32__)
            // Frees a previously owned device, creates a new one and owns it
            // (deleted by the Logger on replacement or destruction).
            void setOutputDev(HardwareSerial* hwsHandle);
        #endif
    }; // class

    #if defined(__ARDUINO__) || defined(__ESP32__)
        // Sets the device of all four channels. ESP32 only: the first call after
        // boot (with a device) then writes the boot marker as an info line
        // "#NEXLOG BOOT reason=<esp_reset_reason(), e.g. ESP_RST_POWERON>",
        // followed by " project=<NEXLOG_PROJECT_ID>" if the build defines the macro
        // NEXLOG_PROJECT_ID (string literal: the project UUID, e.g. the "id" of the
        // firmware's .dbgmon.json), preceded by a line break so that the marker
        // starts at the beginning of a line; the debugMonitor detects the boot by it.
        // Later calls write none.
        void setGlobalOutputDev(HardwareSerial* hwsHandle);
    #endif

    extern Logger debug;
    extern Logger info;
    extern Logger warn;
    extern Logger error;
} // namespace


#ifdef __HTML_LOG
    static bool htmlLogCreated=false;
#endif

#endif //_LOG_H
