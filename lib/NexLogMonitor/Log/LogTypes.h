//
// Created by Nexxy on 21.06.2021.
//

#ifndef UNTITLED_LOGTYPES_H
#define UNTITLED_LOGTYPES_H

#include <stdint.h>


namespace Log
{
    typedef enum __logtype
    {
        debugLog,
        infoLog,
        warnLog,
        errorLog
    } logType;

    typedef enum __color
    {
        BLACK,
        RED,
        GREEN,
        YELLOW,
        BLUE,
        LILA,
        CYAN,
        WHITE,
        STD
    } color_t;
}

#endif //UNTITLED_LOGTYPES_H
