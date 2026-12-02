// Copyright (c) 2026 The Sugarchain En developers
// Distributed under the MIT software license, see the accompanying
// file COPYING or http://www.opensource.org/licenses/mit-license.php.

#include <kj/exception.h>

#include <exception>
#include <iostream>
#include <stdexcept>
#include <stop_token>
#include <string_view>
#include <thread>

#if !defined(__cpp_lib_jthread) || __cpp_lib_jthread < 201911L
#error A complete C++20 joining-thread implementation is required
#endif

int main()
{
    std::jthread worker{[](std::stop_token) {}};
    worker.request_stop();
    worker.join();

    constexpr auto message{"Old mining interface (@2) not supported. Please update your client!"};
    try {
        throw std::runtime_error(message);
    } catch (const std::exception& exception) {
        if (std::string_view{exception.what()} != message) return 1;
    } catch (...) {
        return 2;
    }

    auto caught{kj::runCatchingExceptions([&] { throw std::runtime_error(message); })};
    KJ_IF_MAYBE(exception, caught) {
        std::cout << "description=" << exception->getDescription().cStr() << '\n';
        if (exception->getType() != kj::Exception::Type::FAILED) return 3;
        constexpr auto expected{"std::exception: Old mining interface (@2) not supported. Please update your client!"};
        if (std::string_view{exception->getDescription().cStr()} != expected) return 4;
        std::cout << "standard_exception_and_jthread=matched\n";
        return 0;
    }
    return 5;
}
