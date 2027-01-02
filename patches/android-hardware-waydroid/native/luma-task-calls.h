/* SPDX-License-Identifier: Apache-2.0
 * Calls into Android's task manager wait for the window manager's lock. While
 * Android removes a task it holds that lock and waits for this HAL
 * (closeRemovedTask takes windowsMutex). Host events are also dispatched from
 * inside hwc_set(), which holds windowsMutex while a window is created, so a
 * direct call from any listener can wait for itself until Android's watchdog
 * restarts the system. One worker makes these calls, in order, without locks.
 */
#pragma once
#include <condition_variable>
#include <deque>
#include <functional>
#include <mutex>
#include <thread>
#include <utility>

namespace luma {
class TaskCallQueue {
    std::mutex mutex;
    std::condition_variable wake;
    std::deque<std::function<void()>> calls;
    void run() {
        std::unique_lock<std::mutex> lock(mutex);
        for (;;) {
            wake.wait(lock, [this] { return !calls.empty(); });
            auto call = std::move(calls.front());
            calls.pop_front();
            lock.unlock();
            call();
            call = nullptr;
            lock.lock();
        }
    }
public:
    // Lives as long as the process: a call may be waiting for Android at exit.
    TaskCallQueue() { std::thread([this] { run(); }).detach(); }
    TaskCallQueue(const TaskCallQueue&) = delete;
    TaskCallQueue& operator=(const TaskCallQueue&) = delete;
    // Values and strong references only, never a window.
    void submit(std::function<void()> call) {
        {
            std::lock_guard<std::mutex> lock(mutex);
            calls.push_back(std::move(call));
        }
        wake.notify_one();
    }
};
} // namespace luma
