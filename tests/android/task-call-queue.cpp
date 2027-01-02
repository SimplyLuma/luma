// SPDX-License-Identifier: Apache-2.0
// Android removes a task with the window manager's lock held and waits for the
// HAL's window lock; a host listener runs with the window lock held and calls
// the task manager, which waits for the window manager's lock.
#include "luma-task-calls.h"
#include <atomic>
#include <cassert>
#include <chrono>
#include <future>
#include <iostream>
#include <memory>
#include <vector>

using namespace std::chrono_literals;
// Never destroyed, as in the HAL: its worker outlives main().
static luma::TaskCallQueue& queue() {
    static auto* q = new luma::TaskCallQueue();
    return *q;
}

static bool close_while_focus_moves(bool queued) {
    std::timed_mutex window_manager, windows;
    std::promise<void> removing, listening;
    std::promise<bool> focused;
    auto removed = std::async(std::launch::async, [&] {
        std::lock_guard<std::timed_mutex> held(window_manager);
        removing.set_value();
        listening.get_future().wait();
        std::unique_lock<std::timed_mutex> lock(windows, 300ms);
        return lock.owns_lock();
    });
    auto set_focused_task = [&] {
        std::unique_lock<std::timed_mutex> lock(window_manager, 600ms);
        focused.set_value(lock.owns_lock());
    };
    removing.get_future().wait();
    {
        std::lock_guard<std::timed_mutex> held(windows);
        listening.set_value();
        if (queued) queue().submit(set_focused_task);
        else set_focused_task();
    }
    const bool ok = removed.get();
    return focused.get_future().get() && ok;
}

int main() {
    assert(!close_while_focus_moves(false));  // the direct call waits for itself
    for (int i = 0; i < 50; ++i) assert(close_while_focus_moves(true));

    // A call that Android does not answer blocks neither the caller nor the
    // order of what follows it.
    std::promise<void> answer, done;
    auto answered = answer.get_future().share();
    std::vector<int> order;
    const auto start = std::chrono::steady_clock::now();
    queue().submit([&, answered] { answered.wait(); order.push_back(0); });
    for (int i = 1; i < 100; ++i) queue().submit([&, i] { order.push_back(i); });
    queue().submit([&] { done.set_value(); });
    assert(std::chrono::steady_clock::now() - start < 200ms);
    answer.set_value();
    done.get_future().wait();
    assert(order.size() == 100);
    for (int i = 0; i < 100; ++i) assert(order[i] == i);

    // What a call holds is released after it ran, outside the queue's lock.
    std::promise<void> released;
    std::shared_ptr<void> owned(nullptr, [&](void*) {
        queue().submit([&] { released.set_value(); });
    });
    queue().submit([owned = std::move(owned)] {});
    assert(released.get_future().wait_for(5s) == std::future_status::ready);
    std::cout << "Task calls: no wait under the window lock, order, release outside the queue's lock pass; direct call control waits for itself\n";
}
