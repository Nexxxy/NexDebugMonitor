//
// Created by Nexxy on 18.06.2021.
// credits to goto (c) 2013
//

#ifdef __LOG_LEVEL_DEBUG
    #define  __LOG_LEVEL_INFO
    #define  __LOG_LEVEL_WARN
    #define  __LOG_LEVEL_ERROR
#elif defined __LOG_LEVEL_INFO
    #define  __LOG_LEVEL_WARN
    #define  __LOG_LEVEL_ERROR
#elif defined __LOG_LEVEL_WARN
    #define __LOG_LEVEL_ERROR
#endif

#include <stdio.h>

#include "Log/Log.h"

// add all types of output Devices here :
#if defined(__ARDUINO__)
    #include "Log/LogOut_ArduinoRS232.h"
#elif defined(__ESP32__)
    #include "Log/LogOut_ESP32.h"
    #include <esp_system.h>     // esp_reset_reason() for the boot marker
#endif


#if defined(__ESP32__)
namespace {
    // true once the boot marker has been written (one marker per boot)
    bool bootMarkerWritten = false;

    // name of an esp_reset_reason_t value (all values of ESP-IDF 4.4);
    // string literals only, no heap
    const char* resetReasonName(esp_reset_reason_t reason)
    {
        switch (reason)
        {
            case ESP_RST_UNKNOWN:   return "ESP_RST_UNKNOWN";
            case ESP_RST_POWERON:   return "ESP_RST_POWERON";
            case ESP_RST_EXT:       return "ESP_RST_EXT";
            case ESP_RST_SW:        return "ESP_RST_SW";
            case ESP_RST_PANIC:     return "ESP_RST_PANIC";
            case ESP_RST_INT_WDT:   return "ESP_RST_INT_WDT";
            case ESP_RST_TASK_WDT:  return "ESP_RST_TASK_WDT";
            case ESP_RST_WDT:       return "ESP_RST_WDT";
            case ESP_RST_DEEPSLEEP: return "ESP_RST_DEEPSLEEP";
            case ESP_RST_BROWNOUT:  return "ESP_RST_BROWNOUT";
            case ESP_RST_SDIO:      return "ESP_RST_SDIO";
        }
        return "ESP_RST_UNKNOWN";
    }
}
#endif


namespace Log {
    // Different log instances
    Logger debug(logType::debugLog);
    Logger info(logType::infoLog);
    Logger warn(logType::warnLog);
    Logger error(logType::errorLog);

    // Logger whose line is still open (no endd yet), nullptr if none
    Logger* lastLogOutput;
}

using namespace Log;


/**
 * Constructor
 * param type of the log (debug,info,warn,error)
 */
Logger::Logger(logType type)
{
    this->replaceMe="<!--replaceMe-->";
    this->type=type;
    this->outputDev = nullptr;       // set to null
    this->ownsOutputDev = false;

#ifdef __HTML_LOG
    this->nextMessageToHtml=true;
    this->logFileName="log.html";
    this->cssFileName="log.css";
    if(htmlLogCreated==false)
	{
		string s="loging into file ";
		s+=this->logFileName;
		this->logToStdOut(s);
		s="endd";
		this->logToStdOut(s);
		this->writeFile(this->createCSS(),this->cssFileName);
		this->writeFile(this->createHtmlHeader(),this->logFileName);
		htmlLogCreated=true;
	}
#endif

}

/****
 * Destructor
 */
Logger::~Logger() {
    if (this->ownsOutputDev && this->outputDev != nullptr)
        delete(outputDev);
}


/**
 * operator for const char *
 */
Logger& Logger::operator<<(const char * message)
{
    this->write(message);
    return *this;
}

/**
 * operator for char
 */
Logger& Logger::operator<<(const char message)
{
    char s[2] = { message, '\0' };
    this->write(s);
    return *this;
}

/**
 * operator for int
 */
Logger& Logger::operator<<(const int message)
{
    String s(message);
    this->write(s.c_str());
    return *this;
}

/**
 * operator for unsigned int (also uint32_t and size_t on this toolchain)
 */
Logger& Logger::operator<<(const unsigned int message)
{
    String s(message);
    this->write(s.c_str());
    return *this;
}

/**
 * operator for long
 */
Logger& Logger::operator<<(const long message)
{
    String s(message);
    this->write(s.c_str());
    return *this;
}

/**
 * operator for unsigned long (e.g. millis())
 */
Logger& Logger::operator<<(const unsigned long message)
{
    String s(message);
    this->write(s.c_str());
    return *this;
}

/**
 * operator for long long (int64_t)
 */
Logger& Logger::operator<<(const long long message)
{
    String s(message);
    this->write(s.c_str());
    return *this;
}

/**
 * operator for unsigned long long (uint64_t)
 */
Logger& Logger::operator<<(const unsigned long long message)
{
    String s(message);
    this->write(s.c_str());
    return *this;
}

/**
 * operator for float
 */
Logger& Logger::operator<<(const float message)
{
    String s(message);
    this->write(s.c_str());
    return *this;
}

/**
 * operator for double
 */
Logger& Logger::operator<<(const double message)
{
    String s(message);
    this->write(s.c_str());
    return *this;
}

/**
 * operator for String
 */
Logger& Logger::operator<<(const String& message)
{
    this->write(message.c_str());
    return *this;
}

/**
 * operator for tm (time stamp)
 */
Logger& Logger::operator<<(tm& _timeStamp)
{
    String s("");
    s.concat(_timeStamp.tm_mday);
    s.concat(".");
    s.concat((_timeStamp.tm_mon+1));            // dunno why but add 1 month
    s.concat(".20");
    s.concat((_timeStamp.tm_year-100));
    s.concat(" ");
    s.concat(_timeStamp.tm_hour);
    s.concat(":");
    s.concat(_timeStamp.tm_min);
    s.concat(":");
    s.concat(_timeStamp.tm_sec);

    this->write(s.c_str());
    return *this;
}


/**
 * operator for endd: ends the line, at any position
 * (endd alone gives an empty log line: color + time stamp + line end)
 */
Logger& Logger::operator<<(EndLine)
{
    if (!this->enabled())
        return *this;
    this->beginLine();
    this->outputDev->newLine();
    Log::lastLogOutput = nullptr;
    return *this;
}


/**
 * true if this channel produces output: its level is compiled in
 * (__LOG_LEVEL_* cascade at the top of this file) and an output device is set.
 * The only place of the level filter - fragments and endd both go through here.
 */
bool Logger::enabled() const
{
    if (this->outputDev == nullptr)
        return false;
    switch(this->type)
    {
        case logType::errorLog:
            #ifdef __LOG_LEVEL_ERROR
                return true;
            #endif
            break;

        case logType::warnLog:
            #ifdef __LOG_LEVEL_WARN
                return true;
            #endif
            break;

        case logType::debugLog:
            #ifdef __LOG_LEVEL_DEBUG
                return true;
            #endif
            break;

        case logType::infoLog:
            #ifdef __LOG_LEVEL_INFO
                return true;
            #endif
            break;
    }
    return false;
}

/**
 * start a line for this Logger unless it already has the open line:
 * a line left open by another Logger is ended on that Logger's device first,
 * then color + time stamp ("<millis> ] ") are written. Caller checks enabled().
 */
void Logger::beginLine()
{
    if (Log::lastLogOutput == this)
        return;

    if (Log::lastLogOutput != nullptr && Log::lastLogOutput->outputDev != nullptr)
        Log::lastLogOutput->outputDev->newLine();

    char timestamp[16];     // "4294967295 ] " + '\0' fits
    snprintf(timestamp, sizeof(timestamp), "%lu ] ", (unsigned long)millis());

    this->setColorPerType();
    this->outputDev->print(timestamp);
    Log::lastLogOutput = this;
}

/**
 * write one fragment directly to the output device (no buffering);
 * a nullptr text writes nothing and changes no state
 */
void Logger::write(const char* text)
{
    if (text == nullptr || !this->enabled())
        return;
    this->beginLine();
    this->outputDev->print(text);
}

#ifdef __HTML_LOG
/**
 * log output is written to a file
 */
void Log::logToHTML(std::string message)
{
    string html;
    std::string addon =this->getTime();

    if(this->nextMessageToHtml==true)
    {
        html+="<tr>\r";
        html+="<td>"+this->getTypeForHtml()+"</td>\r";
        html+="<td>"+addon+"</td>\r";
        html+="<td>"+message;
        html+=this->replaceMe;
        this->nextMessageToHtml=false;
    }
    else // 21.10.2013 goto handle other messages without attached type
    {
        if(message=="endd")
        {
            this->nextMessageToHtml=true;
            html+="</td>\r";
            html+="</tr>\r";
            html+=this->replaceMe;
        }
        else
        {
            html+=message+"\r";
            html+=this->replaceMe;
        }
    }

    this->addMessageToFile(html);
}


/**
 * add a messes to a file
 */
void Log::addMessageToFile(std::string message)
{
    string fileContent;
    ifstream iStream;
    std::stringstream output;

    // 21.10.2013 goto open file
    iStream.open(this->logFileName);

    string oneLine;

    while(getline ( iStream, oneLine ))
    {
        fileContent+=oneLine;

    }

    // 21.10.2013 goto replace
    size_t f = fileContent.find(this->replaceMe);

    fileContent.replace(f, this->replaceMe.length(), message);

    this->writeFile(fileContent,this->logFileName);


}

/**
 * write fileContent to file -> old content is overwriten
 */
void Log::writeFile(std::string fileContent,const char* fileName)
{
    // 21.10.2013 goto write file
    ofstream oStream;
    oStream.open(fileName);

    oStream<<fileContent;
    oStream.close();

}




/**
 * create emty content for an html file
 */
std::string Log::createHtmlHeader()
{
    string ret;
    ret="<html>\r";

    ret+="<head>";
    ret+="<title>Project log</title>";
    ret+="<link rel=\"stylesheet\" type=\"text/css\" href=\"log.css\">";

    ret+="</head>\r";

    ret+="<body>\r";
    ret+="<h1>I'am the LOGer :-)</h1>";
    ret+="<div class=logLevel>current log level ->"+this->getlogLevel()+"</div>\r";
    ret+="<div class='CSSTableGenerator'>";
    ret+="<table>\r";
    ret+="<tr>\r";
    ret+="<td>Type</td>\r";
    ret+="<td>Time</td>\r";
    ret+="<td>Message</td>\r";
    ret+="</tr>\r";
    ret+=this->replaceMe;
    ret+="</table>\r";
    ret+="</div>";
    ret+="</body>\r";
    ret+="</html>";

    return ret;
}

/**
 * author goto
 * 28.10.2013
 *
 */
std::string Log::createCSS()
{
    string ret;
    ret+="body{background-color: white;}\r";
    ret+="p{color:  blue;}\r";
    ret+="h1{color: black;}\r";
    ret+=".info {color:green;font-weight: bold;}\r";
    ret+=".warn {color:blue;font-weight: bold;}\r";
    ret+=".debug {color:black;font-weight: bold;}\r";
    ret+=".error {color:red;font-weight: bold;}\r";
    ret+=".logLevel {color:black;}\r";

    ret+=".CSSTableGenerator {	margin:0px;padding:0px;	width:100%;	box-shadow: 10px 10px 5px #888888;	border:1px solid #000000;		-moz-border-radius-bottomleft:0px;	-webkit-border-bottom-left-radius:0px;	border-bottom-left-radius:0px;		-moz-border-radius-bottomright:0px;	-webkit-border-bottom-right-radius:0px;	border-bottom-right-radius:0px;		-moz-border-radius-topright:0px;	-webkit-border-top-right-radius:0px;	border-top-right-radius:0px;		-moz-border-radius-topleft:0px;	-webkit-border-top-left-radius:0px;	border-top-left-radius:0px;}.CSSTableGenerator table{	width:100%;	height:100%;	margin:0px;padding:0px;}.CSSTableGenerator tr:last-child td:last-child {	-moz-border-radius-bottomright:0px;	-webkit-border-bottom-right-radius:0px;	border-bottom-right-radius:0px;}.CSSTableGenerator table tr:first-child td:first-child {	-moz-border-radius-topleft:0px;	-webkit-border-top-left-radius:0px;	border-top-left-radius:0px;}.CSSTableGenerator table tr:first-child td:last-child {	-moz-border-radius-topright:0px;	-webkit-border-top-right-radius:0px;	border-top-right-radius:0px;}.CSSTableGenerator tr:last-child td:first-child{	-moz-border-radius-bottomleft:0px;	-webkit-border-bottom-left-radius:0px;	border-bottom-left-radius:0px;}.CSSTableGenerator tr:hover td{	}.CSSTableGenerator tr:nth-child(odd){ background-color:#ffffff; }.CSSTableGenerator tr:nth-child(even)    { background-color:#ffffff; }.CSSTableGenerator td{	vertical-align:middle;			border:1px solid #000000;	border-width:0px 1px 1px 0px;	text-align:left;	padding:7px;	font-size:14px;	font-family:Arial;	font-weight:normal;	color:#000000;}.CSSTableGenerator tr:last-child td{	border-width:0px 1px 0px 0px;}.CSSTableGenerator tr td:last-child{	border-width:0px 0px 1px 0px;}.CSSTableGenerator tr:last-child td:last-child{	border-width:0px 0px 0px 0px;}.CSSTableGenerator tr:first-child td{		background:-o-linear-gradient(bottom, #4c4c4c 5%, #000000 100%);	background:-webkit-gradient( linear, left top, left bottom, color-stop(0.05, #4c4c4c), color-stop(1, #000000) );	background:-moz-linear-gradient( center top, #4c4c4c 5%, #000000 100% );	filter:progid:DXImageTransform.Microsoft.gradient(startColorstr='#4c4c4c', endColorstr='#000000');	background: -o-linear-gradient(top,#4c4c4c,000000);	background-color:#4c4c4c;	border:0px solid #000000;	text-align:center;	border-width:0px 0px 1px 1px;	font-size:20px;	font-family:Arial;	font-weight:bold;	color:#ffffff;}.CSSTableGenerator tr:first-child:hover td{	background:-o-linear-gradient(bottom, #4c4c4c 5%, #000000 100%);	background:-webkit-gradient( linear, left top, left bottom, color-stop(0.05, #4c4c4c), color-stop(1, #000000) );	background:-moz-linear-gradient( center top, #4c4c4c 5%, #000000 100% );	filter:progid:DXImageTransform.Microsoft.gradient(startColorstr='#4c4c4c', endColorstr='#000000');	background: -o-linear-gradient(top,#4c4c4c,000000);	background-color:#4c4c4c;}.CSSTableGenerator tr:first-child td:first-child{	border-width:0px 0px 1px 0px;}.CSSTableGenerator tr:first-child td:last-child{	border-width:0px 0px 1px 1px;}";
    return ret;
}
#endif // __HTML_LOG

/**
 */
String Logger::getLogLevel()
{
    String ret;

    // most verbose active level wins (the levels cascade at the top of this file)
#if defined(__LOG_LEVEL_DEBUG)
    ret="LOG_LEVEL_DEBUG";
#elif defined(__LOG_LEVEL_INFO)
    ret="LOG_LEVEL_INFO";
#elif defined(__LOG_LEVEL_WARN)
    ret="LOG_LEVEL_WARN";
#elif defined(__LOG_LEVEL_ERROR)
    ret="LOG_LEVEL_ERROR";
#endif
    return ret;
}


void Logger::setColorPerType()
{
    switch(this->type)
    {
        case debugLog:
            this->outputDev->setColor(color_t::WHITE);
            break;
        case infoLog:
            this->outputDev->setColor(color_t::GREEN);
            break;
        case warnLog:
            this->outputDev->setColor(color_t::BLUE);
            break;
        case errorLog:
            this->outputDev->setColor(color_t::RED);
            break;
    }

}

#ifdef __HTML_LOG
/**
 * return type as string
 */
String Log::getTypeForHtml()
{
    String sType=this->getType();

    switch(this->type)
    {
        case debugLog:
            sType= "<div class='debug'>"+sType+"</div>";
            break;
        case infoLog:
            sType= "<div class='info'>"+sType+"</div>";
            break;
        case warnLog:
            sType= "<div class='warn'>"+sType+"</div>";
            break;
        case errorLog:
            sType= "<div class='error'>"+sType+"</div>";
            break;
    }
    return sType;
}
#endif // __HTML_LOG

/**
 * author goto
 * return type as string
 */
String Logger::getType()
{
    String sType;

    switch(this->type)
    {
        case debugLog:
            sType= " Debug ";
            break;
        case infoLog:
            sType= " Info  ";
            break;
        case warnLog:
            sType= " Warn  ";
            break;
        case errorLog:
            sType= " Error ";
            break;
    }

    return sType;
}


/**
 * author goto
 * 28.10.2013
 *
 */
String Logger::getTime()
{
    // time_t now = time(nullptr);
    String time = String(millis());
    time.concat(" ] ");
    return time;
//    tm *ltm = localtime(&now);
//
//    String time;
//    time.concat(ltm->tm_hour);
//    time.concat(":");
//    time.concat(ltm->tm_min);
//    time.concat(":");
//    time.concat(ltm->tm_sec);
//    return time;
}

void Logger::setOutputDev(LogOutInterface *outputDev)
{
    // free only a device we created ourselves; the passed one stays owned by the caller
    if (this->ownsOutputDev && this->outputDev != nullptr)
        delete (this->outputDev);
    this->outputDev = outputDev;
    this->ownsOutputDev = false;
}

void Logger::setOutputDev(HardwareSerial *hwsHandle)
{
    if (this->ownsOutputDev && this->outputDev != nullptr)
        delete (this->outputDev);
    this->outputDev = nullptr;
    this->ownsOutputDev = false;
    #if defined(__ARDUINO__)
        this->outputDev = (LogOutInterface*)(new LogOut_ArduinoRS232(hwsHandle));
    #elif defined(__ESP32__)
        this->outputDev = (LogOutInterface*)(new LogOut_ESP32(hwsHandle));
    #endif
    this->ownsOutputDev = (this->outputDev != nullptr);

}

void Log::setGlobalOutputDev(HardwareSerial *hwsHandle)
{
    info.setOutputDev(hwsHandle);
    debug.setOutputDev(hwsHandle);
    error.setOutputDev(hwsHandle);
    warn.setOutputDev(hwsHandle);

#if defined(__ESP32__)
    // boot marker: first line after boot on the info channel, written once
    // (on the first call with a device; later calls / device changes write none)
    if (hwsHandle != nullptr && !bootMarkerWritten)
    {
        bootMarkerWritten = true;
    #if defined(__LOG_LEVEL_INFO)
        // line break before the marker (no color, no time stamp): output before it
        // without a line end (e.g. ROM boot text at another baud rate) must not
        // swallow the marker - it has to start at the beginning of a line.
        // An open lib line counts as ended by this break.
        hwsHandle->print("\r\n");
        Log::lastLogOutput = nullptr;
    #endif
        info << "#NEXLOG BOOT reason=" << resetReasonName(esp_reset_reason());
    #if defined(NEXLOG_PROJECT_ID)
        // project id of the firmware: string literal from the build, e.g. the "id"
        // of the project's .dbgmon.json; the debugMonitor maps the board by it
        info << " project=" << NEXLOG_PROJECT_ID;
    #endif
        info << endd;
    }
#endif
}