// Copyright (c) 2012-present The Bitcoin Core developers
// Distributed under the MIT software license, see the accompanying
// file COPYING or http://www.opensource.org/licenses/mit-license.php.

#include <random.h>
#include <scheduler.h>
#include <util/time.h>

#include <boost/test/unit_test.hpp>

#if (defined(__APPLE__) && defined(__x86_64__)) || \
    (defined(WIN32) && defined(__MINGW32__) && defined(_UCRT) && (defined(__x86_64__) || defined(_M_X64)))
#include <array>
#include <memory>
#endif
#if defined(__APPLE__) && defined(__x86_64__)
#include <atomic>
#endif
#include <functional>
#if defined(__APPLE__) || (defined(WIN32) && defined(__MINGW32__) && defined(_UCRT) && (defined(__x86_64__) || defined(_M_X64)))
#include <future>
#endif
#include <mutex>
#include <stdexcept>
#include <thread>
#include <vector>

#if defined(__APPLE__) && defined(__x86_64__)
struct SchedulerWaiterTestAccess {
    static bool WaitForSleeper(CScheduler& scheduler)
    {
        const auto deadline{std::chrono::steady_clock::now() + 5s};
        do {
            if (WITH_LOCK(scheduler.newTaskMutex, return scheduler.m_waiting_threads != 0)) return true;
            std::this_thread::yield();
        } while (std::chrono::steady_clock::now() < deadline);
        return false;
    }
    static size_t WaitingThreads(CScheduler& scheduler)
    {
        return WITH_LOCK(scheduler.newTaskMutex, return scheduler.m_waiting_threads);
    }
    static bool WaitForSpinner(CScheduler& scheduler)
    {
        const auto deadline{std::chrono::steady_clock::now() + 5s};
        do {
            if (WITH_LOCK(scheduler.newTaskMutex, return scheduler.m_spinning_threads != 0)) return true;
            std::this_thread::yield();
        } while (std::chrono::steady_clock::now() < deadline);
        return false;
    }
    static size_t SpinningThreads(CScheduler& scheduler)
    {
        return WITH_LOCK(scheduler.newTaskMutex, return scheduler.m_spinning_threads);
    }
    static void InterruptSpinnerWithTaskLock(CScheduler& scheduler, std::function<void()> func)
    {
        LOCK(scheduler.newTaskMutex);
        // Force the spinner to contend for the predicate lock with a real
        // producer. Either lock acquisition order must preserve its wakeup.
        scheduler.m_queue_revision.store(scheduler.m_queue_revision.load(std::memory_order_relaxed) + 1,
                                         std::memory_order_release);
        func();
    }
};
#endif

#if defined(__APPLE__) && defined(__x86_64__)
struct ValidationSemaphoreTestAccess {
    static bool WaitForSleeping(ValidationTaskRunner& runner)
    {
        const auto deadline{std::chrono::steady_clock::now() + 5s};
        do {
            if (WITH_LOCK(runner.m_mutex, return runner.m_sleeping)) return true;
            std::this_thread::yield();
        } while (std::chrono::steady_clock::now() < deadline);
        return false;
    }
    static bool WaitForCapacityWaiters(ValidationTaskRunner& runner, size_t count)
    {
        const auto deadline{std::chrono::steady_clock::now() + 5s};
        do {
            if (WITH_LOCK(runner.m_mutex, return runner.m_capacity_waiters >= count)) return true;
            std::this_thread::yield();
        } while (std::chrono::steady_clock::now() < deadline);
        return false;
    }
    static bool QueueMutexAvailable(ValidationTaskRunner& runner)
    {
        bool available{false};
        // Probe from another thread: recursive mutex ownership must not make
        // a callback running under the queue lock appear to be safe.
        std::thread probe{[&] {
            TRY_LOCK(runner.m_mutex, lock);
            available = bool(lock);
        }};
        probe.join();
        return available;
    }
};
#endif

BOOST_AUTO_TEST_SUITE(scheduler_tests)

#if defined(__APPLE__) && defined(__x86_64__)
BOOST_AUTO_TEST_CASE(scheduler_idle_spin_dispatches_enqueued_work)
{
    CScheduler scheduler{1h};
    int calls{0};
    std::promise<void> finished;
    auto result{finished.get_future()};
    scheduler.scheduleFromNow([&] { ++calls; }, 0ms);
    std::thread worker{[&] { scheduler.serviceQueue(); }};
    const bool spinning{SchedulerWaiterTestAccess::WaitForSpinner(scheduler)};
    const size_t sleepers{SchedulerWaiterTestAccess::WaitingThreads(scheduler)};
    scheduler.scheduleFromNow([&] { ++calls; finished.set_value(); }, 0ms);
    const auto status{result.wait_for(5s)};
    scheduler.stop();
    worker.join();
    BOOST_CHECK(spinning);
    BOOST_CHECK_EQUAL(sleepers, 0U);
    BOOST_CHECK(status == std::future_status::ready);
    BOOST_CHECK_EQUAL(calls, 2);
    BOOST_CHECK_EQUAL(SchedulerWaiterTestAccess::SpinningThreads(scheduler), 0U);
}

BOOST_AUTO_TEST_CASE(scheduler_idle_spin_wait_registration_handoff)
{
    CScheduler scheduler{1h};
    std::promise<void> finished, producer_started;
    auto result{finished.get_future()};
    auto started{producer_started.get_future()};
    scheduler.scheduleFromNow([] {}, 0ms);
    std::thread worker{[&] { scheduler.serviceQueue(); }};
    const bool spinning{SchedulerWaiterTestAccess::WaitForSpinner(scheduler)};
    std::thread producer;
    SchedulerWaiterTestAccess::InterruptSpinnerWithTaskLock(scheduler, [&] {
        producer = std::thread{[&] {
            producer_started.set_value();
            scheduler.scheduleFromNow([&] { finished.set_value(); }, 0ms);
        }};
        started.wait();
    });
    const auto status{result.wait_for(5s)};
    producer.join();
    scheduler.stop();
    worker.join();
    BOOST_CHECK(spinning);
    BOOST_CHECK(status == std::future_status::ready);
    BOOST_CHECK_EQUAL(SchedulerWaiterTestAccess::WaitingThreads(scheduler), 0U);
}

BOOST_AUTO_TEST_CASE(scheduler_idle_spin_future_head_and_mock_forward)
{
    CScheduler scheduler{1h};
    std::atomic<bool> early_ran{false}, late_ran{false};
    std::promise<void> finished;
    auto result{finished.get_future()};
    const auto now{std::chrono::steady_clock::now()};
    scheduler.schedule([&] { late_ran = true; }, now + 2h);
    scheduler.scheduleFromNow([] {}, 0ms);
    std::thread worker{[&] { scheduler.serviceQueue(); }};
    const bool spinning{SchedulerWaiterTestAccess::WaitForSpinner(scheduler)};
    scheduler.schedule([&] { early_ran = true; finished.set_value(); }, now + 1h);
    // A revision interrupts this one opportunity. With no new completed work,
    // the worker must enter the original timed wait, rather than spin again.
    const bool sleeping{SchedulerWaiterTestAccess::WaitForSleeper(scheduler)};
    const bool ran_before_forward{early_ran.load() || late_ran.load()};
    scheduler.MockForward(1h);
    const auto status{result.wait_for(5s)};
    scheduler.stop();
    worker.join();
    BOOST_CHECK(spinning);
    BOOST_CHECK(sleeping);
    BOOST_CHECK(!ran_before_forward);
    BOOST_CHECK(status == std::future_status::ready);
    BOOST_CHECK(early_ran.load());
    BOOST_CHECK(!late_ran.load());
}

BOOST_AUTO_TEST_CASE(scheduler_idle_spin_future_deadline_not_early)
{
    CScheduler scheduler{1h};
    const auto future{std::chrono::steady_clock::now() + 20ms};
    std::chrono::steady_clock::time_point ran;
    std::vector<int> order;
    scheduler.scheduleFromNow([] {}, 0ms);
    scheduler.schedule([&] { ran = std::chrono::steady_clock::now(); order.push_back(1); }, future);
    scheduler.schedule([&] { order.push_back(2); }, future);
    scheduler.StopWhenDrained();
    scheduler.serviceQueue();
    // This checks deadline ordering, not a sub-millisecond completion budget.
    BOOST_CHECK(ran >= future);
    const std::vector<int> expected{1, 2};
    BOOST_CHECK_EQUAL_COLLECTIONS(order.begin(), order.end(), expected.begin(), expected.end());
    BOOST_CHECK_EQUAL(SchedulerWaiterTestAccess::SpinningThreads(scheduler), 0U);
}
#endif



#if defined(__APPLE__) && defined(__x86_64__)
BOOST_AUTO_TEST_CASE(scheduler_idle_spin_stop_and_drain)
{
    for (const bool drain : {false, true}) {
        CScheduler scheduler{1h};
        int calls{0};
        scheduler.scheduleFromNow([&] { ++calls; }, 0ms);
        std::thread worker{[&] { scheduler.serviceQueue(); }};
        const bool spinning{SchedulerWaiterTestAccess::WaitForSpinner(scheduler)};
        if (drain) {
            scheduler.StopWhenDrained();
        } else {
            scheduler.stop();
        }
        worker.join();
        BOOST_CHECK(spinning);
        BOOST_CHECK_EQUAL(calls, 1);
        BOOST_CHECK(!scheduler.AreThreadsServicingQueue());
        BOOST_CHECK_EQUAL(SchedulerWaiterTestAccess::SpinningThreads(scheduler), 0U);
        BOOST_CHECK_EQUAL(SchedulerWaiterTestAccess::WaitingThreads(scheduler), 0U);
    }
}

BOOST_AUTO_TEST_CASE(scheduler_idle_spin_budget_expires_to_wait)
{
    for (const auto budget : {0ms, 10ms}) {
        for (const bool future_head : {false, true}) {
            CScheduler scheduler{budget};
            int calls{0};
            bool future_ran{false};
            if (future_head) scheduler.scheduleFromNow([&] { future_ran = true; }, 1h);
            scheduler.scheduleFromNow([&] { ++calls; }, 0ms);
            std::thread worker{[&] { scheduler.serviceQueue(); }};
            // Observe eventual blocking instead of asserting a short wall time.
            // This also rejects continuous rearming with no completed callback.
            const bool sleeping{SchedulerWaiterTestAccess::WaitForSleeper(scheduler)};
            const size_t spinning{SchedulerWaiterTestAccess::SpinningThreads(scheduler)};
            scheduler.stop();
            worker.join();
            BOOST_CHECK(sleeping);
            BOOST_CHECK_EQUAL(spinning, 0U);
            BOOST_CHECK_EQUAL(calls, 1);
            BOOST_CHECK(!future_ran);
        }
    }
}

BOOST_AUTO_TEST_CASE(scheduler_idle_spin_exception_accounting)
{
    CScheduler scheduler{1h};
    scheduler.scheduleFromNow([] { throw std::runtime_error{"scheduler callback"}; }, 0ms);
    BOOST_CHECK_THROW(scheduler.serviceQueue(), std::runtime_error);
    BOOST_CHECK(!scheduler.AreThreadsServicingQueue());
    BOOST_CHECK_EQUAL(SchedulerWaiterTestAccess::SpinningThreads(scheduler), 0U);
    BOOST_CHECK_EQUAL(SchedulerWaiterTestAccess::WaitingThreads(scheduler), 0U);
    int calls{0};
    scheduler.scheduleFromNow([&] { ++calls; scheduler.stop(); }, 0ms);
    scheduler.scheduleFromNow([&] { calls += 100; }, 0ms);
    BOOST_CHECK_NO_THROW(scheduler.serviceQueue());
    BOOST_CHECK_EQUAL(calls, 1);
    BOOST_CHECK(!scheduler.AreThreadsServicingQueue());
}

BOOST_AUTO_TEST_CASE(scheduler_idle_spin_preserves_other_worker_wakeup)
{
    CScheduler scheduler{1h};
    std::promise<void> blocked, release_blocked, finished;
    auto entered{blocked.get_future()};
    auto release{release_blocked.get_future()};
    auto result{finished.get_future()};
    scheduler.scheduleFromNow([] {}, 0ms);
    std::thread first{[&] { scheduler.serviceQueue(); }};
    const bool spinning{SchedulerWaiterTestAccess::WaitForSpinner(scheduler)};
    std::thread second{[&] { scheduler.serviceQueue(); }};
    const bool sleeping{SchedulerWaiterTestAccess::WaitForSleeper(scheduler)};
    scheduler.scheduleFromNow([&] { blocked.set_value(); release.wait(); }, 0ms);
    const auto started{entered.wait_for(5s)};
    scheduler.scheduleFromNow([&] { finished.set_value(); }, 0ms);
    const auto completed{result.wait_for(5s)};
    // Always release the first callback before assertions and thread joins.
    release_blocked.set_value();
    scheduler.stop();
    first.join();
    second.join();
    BOOST_CHECK(spinning);
    BOOST_CHECK(sleeping);
    BOOST_CHECK(started == std::future_status::ready);
    BOOST_CHECK(completed == std::future_status::ready);
    BOOST_CHECK_EQUAL(SchedulerWaiterTestAccess::SpinningThreads(scheduler), 0U);
    BOOST_CHECK_EQUAL(SchedulerWaiterTestAccess::WaitingThreads(scheduler), 0U);
}
#endif

static void microTask(CScheduler& s, std::mutex& mutex, int& counter, int delta, std::chrono::steady_clock::time_point rescheduleTime)
{
    {
        std::lock_guard<std::mutex> lock(mutex);
        counter += delta;
    }
    auto noTime = std::chrono::steady_clock::time_point::min();
    if (rescheduleTime != noTime) {
        CScheduler::Function f = std::bind_front(&microTask, std::ref(s), std::ref(mutex), std::ref(counter), -delta + 1, noTime);
        s.schedule(f, rescheduleTime);
    }
}

BOOST_AUTO_TEST_CASE(manythreads)
{
    // Stress test: hundreds of microsecond-scheduled tasks,
    // serviced by 10 threads.
    //
    // So... ten shared counters, which if all the tasks execute
    // properly will sum to the number of tasks done.
    // Each task adds or subtracts a random amount from one of the
    // counters, and then schedules another task 0-1000
    // microseconds in the future to subtract or add from
    // the counter -random_amount+1, so in the end the shared
    // counters should sum to the number of initial tasks performed.
    CScheduler microTasks;

    std::mutex counterMutex[10];
    int counter[10] = { 0 };
    FastRandomContext rng{/*fDeterministic=*/true};
    auto zeroToNine = [](FastRandomContext& rc) -> int { return rc.randrange(10); }; // [0, 9]
    auto randomMsec = [](FastRandomContext& rc) -> int { return -11 + (int)rc.randrange(1012); }; // [-11, 1000]
    auto randomDelta = [](FastRandomContext& rc) -> int { return -1000 + (int)rc.randrange(2001); }; // [-1000, 1000]

    auto start = std::chrono::steady_clock::now();
    auto now = start;
    std::chrono::steady_clock::time_point first, last;
    size_t nTasks = microTasks.getQueueInfo(first, last);
    BOOST_CHECK(nTasks == 0);

    for (int i = 0; i < 100; ++i) {
        auto t = now + std::chrono::microseconds(randomMsec(rng));
        auto tReschedule = now + std::chrono::microseconds(500 + randomMsec(rng));
        int whichCounter = zeroToNine(rng);
        CScheduler::Function f = std::bind_front(&microTask, std::ref(microTasks),
                                             std::ref(counterMutex[whichCounter]), std::ref(counter[whichCounter]),
                                             randomDelta(rng), tReschedule);
        microTasks.schedule(f, t);
    }
    nTasks = microTasks.getQueueInfo(first, last);
    BOOST_CHECK(nTasks == 100);
    BOOST_CHECK(first < last);
    BOOST_CHECK(last > now);

    // As soon as these are created they will start running and servicing the queue
    std::vector<std::thread> microThreads;
    microThreads.reserve(10);
    for (int i = 0; i < 5; i++)
        microThreads.emplace_back(std::bind_front(&CScheduler::serviceQueue, &microTasks));

    UninterruptibleSleep(std::chrono::microseconds{600});
    now = std::chrono::steady_clock::now();

    // More threads and more tasks:
    for (int i = 0; i < 5; i++)
        microThreads.emplace_back(std::bind_front(&CScheduler::serviceQueue, &microTasks));
    for (int i = 0; i < 100; i++) {
        auto t = now + std::chrono::microseconds(randomMsec(rng));
        auto tReschedule = now + std::chrono::microseconds(500 + randomMsec(rng));
        int whichCounter = zeroToNine(rng);
        CScheduler::Function f = std::bind_front(&microTask, std::ref(microTasks),
                                             std::ref(counterMutex[whichCounter]), std::ref(counter[whichCounter]),
                                             randomDelta(rng), tReschedule);
        microTasks.schedule(f, t);
    }

    // Drain the task queue then exit threads
    microTasks.StopWhenDrained();
    // wait until all the threads are done
    for (auto& thread: microThreads) {
        if (thread.joinable()) thread.join();
    }

    int counterSum = 0;
    for (int i = 0; i < 10; i++) {
        BOOST_CHECK(counter[i] != 0);
        counterSum += counter[i];
    }
    BOOST_CHECK_EQUAL(counterSum, 200);
}

BOOST_AUTO_TEST_CASE(wait_until_past)
{
    std::condition_variable condvar;
    Mutex mtx;
    WAIT_LOCK(mtx, lock);

    const auto no_wait = [&](const std::chrono::seconds& d) {
        return condvar.wait_until(lock, std::chrono::steady_clock::now() - d);
    };

    BOOST_CHECK(std::cv_status::timeout == no_wait(std::chrono::seconds{1}));
    BOOST_CHECK(std::cv_status::timeout == no_wait(std::chrono::minutes{1}));
    BOOST_CHECK(std::cv_status::timeout == no_wait(std::chrono::hours{1}));
    BOOST_CHECK(std::cv_status::timeout == no_wait(std::chrono::hours{10}));
    BOOST_CHECK(std::cv_status::timeout == no_wait(std::chrono::hours{100}));
    BOOST_CHECK(std::cv_status::timeout == no_wait(std::chrono::hours{1000}));
}

BOOST_AUTO_TEST_CASE(singlethreadedscheduler_ordered)
{
    CScheduler scheduler;

    // each queue should be well ordered with respect to itself but not other queues
    SerialTaskRunner queue1(scheduler);
    SerialTaskRunner queue2(scheduler);

    // create more threads than queues
    // if the queues only permit execution of one task at once then
    // the extra threads should effectively be doing nothing
    // if they don't we'll get out of order behaviour
    std::vector<std::thread> threads;
    threads.reserve(5);
    for (int i = 0; i < 5; ++i) {
        threads.emplace_back([&] { scheduler.serviceQueue(); });
    }

    // these are not atomic, if SerialTaskRunner prevents
    // parallel execution at the queue level no synchronization should be required here
    int counter1 = 0;
    int counter2 = 0;

    // just simply count up on each queue - if execution is properly ordered then
    // the callbacks should run in exactly the order in which they were enqueued
    for (int i = 0; i < 100; ++i) {
        queue1.insert([i, &counter1]() {
            bool expectation = i == counter1++;
            assert(expectation);
        });

        queue2.insert([i, &counter2]() {
            bool expectation = i == counter2++;
            assert(expectation);
        });
    }

    // finish up
    scheduler.StopWhenDrained();
    for (auto& thread: threads) {
        if (thread.joinable()) thread.join();
    }

    BOOST_CHECK_EQUAL(counter1, 100);
    BOOST_CHECK_EQUAL(counter2, 100);
}

#if defined(__APPLE__) && defined(__x86_64__)
BOOST_AUTO_TEST_CASE(scheduler_wakes_other_worker_while_callback_blocked)
{
    CScheduler scheduler;
    std::promise<void> first_started, release_first, second_finished;
    auto first_ready{first_started.get_future()};
    auto release{release_first.get_future()};
    auto second_ready{second_finished.get_future()};
    scheduler.scheduleFromNow([&] {
        first_started.set_value();
        release.wait();
    }, 0ms);
    std::thread first_worker{[&] { scheduler.serviceQueue(); }};
    std::thread second_worker{[&] { scheduler.serviceQueue(); }};
    const auto started{first_ready.wait_for(5s)};
    const bool sleeping{SchedulerWaiterTestAccess::WaitForSleeper(scheduler)};
    // The blocked callback cannot service this task. A different worker must
    // wake even though another task is currently executing.
    scheduler.scheduleFromNow([&] { second_finished.set_value(); }, 0ms);
    const auto finished{second_ready.wait_for(5s)};
    release_first.set_value();
    scheduler.StopWhenDrained();
    first_worker.join();
    second_worker.join();
    BOOST_CHECK(started == std::future_status::ready);
    BOOST_CHECK(sleeping);
    BOOST_CHECK(finished == std::future_status::ready);
    BOOST_CHECK_EQUAL(SchedulerWaiterTestAccess::WaitingThreads(scheduler), 0U);
}

BOOST_AUTO_TEST_CASE(scheduler_new_earliest_deadline_wakes_worker)
{
    CScheduler scheduler;
    std::promise<void> immediate_finished;
    auto finished{immediate_finished.get_future()};
    bool future_ran{false};
    scheduler.scheduleFromNow([&] { future_ran = true; }, 1h);
    std::thread worker{[&] { scheduler.serviceQueue(); }};
    const bool sleeping{SchedulerWaiterTestAccess::WaitForSleeper(scheduler)};
    scheduler.scheduleFromNow([&] { immediate_finished.set_value(); }, 0ms);
    const auto status{finished.wait_for(5s)};
    scheduler.stop();
    worker.join();
    BOOST_CHECK(status == std::future_status::ready);
    BOOST_CHECK(sleeping);
    BOOST_CHECK(!future_ran);
    BOOST_CHECK_EQUAL(SchedulerWaiterTestAccess::WaitingThreads(scheduler), 0U);
}

BOOST_AUTO_TEST_CASE(scheduler_due_tasks_keep_order_and_future_deadlines)
{
    CScheduler scheduler;
    std::vector<int> order;
    const auto past{std::chrono::steady_clock::now() - 1s};
    const auto future{std::chrono::steady_clock::now() + 20ms};
    std::chrono::steady_clock::time_point executed_at;
    scheduler.schedule([&] { order.push_back(3); }, past + 2ms);
    scheduler.schedule([&] { order.push_back(4); }, past + 2ms);
    scheduler.schedule([&] {
        order.push_back(1);
        // A newly queued due task must use deadline order, including while
        // already draining, without changing FIFO order for equal deadlines.
        scheduler.schedule([&] { order.push_back(2); }, past + 1ms);
    }, past);
    scheduler.schedule([&] {
        executed_at = std::chrono::steady_clock::now();
        order.push_back(5);
    }, future);
    scheduler.StopWhenDrained();
    scheduler.serviceQueue();

    const std::vector<int> expected{1, 2, 3, 4, 5};
    BOOST_CHECK_EQUAL_COLLECTIONS(order.begin(), order.end(), expected.begin(), expected.end());
    BOOST_CHECK(executed_at >= future);
    std::chrono::steady_clock::time_point first, last;
    BOOST_CHECK_EQUAL(scheduler.getQueueInfo(first, last), 0U);
}

BOOST_AUTO_TEST_CASE(scheduler_due_tasks_respect_immediate_shutdown)
{
    CScheduler scheduler;
    std::vector<int> order;
    const auto past{std::chrono::steady_clock::now() - 1s};
    scheduler.schedule([&] { order.push_back(1); }, past);
    scheduler.schedule([&] {
        order.push_back(2);
        scheduler.stop();
    }, past + 1ms);
    scheduler.schedule([&] { order.push_back(3); }, past + 2ms);
    scheduler.serviceQueue();

    const std::vector<int> expected{1, 2};
    BOOST_CHECK_EQUAL_COLLECTIONS(order.begin(), order.end(), expected.begin(), expected.end());
    std::chrono::steady_clock::time_point first, last;
    BOOST_CHECK_EQUAL(scheduler.getQueueInfo(first, last), 1U);
}
#endif

#if defined(__APPLE__) && (defined(__aarch64__) || defined(__x86_64__))
BOOST_AUTO_TEST_CASE(validation_worker_capacity_and_shutdown)
{
    ValidationTaskRunner runner;
    std::vector<int> order;
    std::thread::id worker_id;
    std::thread::id draining_id;
    std::promise<void> first_started, release_first, release_last;
    auto first_gate{release_first.get_future()};
    auto last_gate{release_last.get_future()};

    runner.insert([&] {
        worker_id = std::this_thread::get_id();
        order.push_back(1);
        first_started.set_value();
        first_gate.wait();
    });
    first_started.get_future().wait();
    runner.insert([&] {
        order.push_back(2);
        // The last callback waits inside its body. Queue capacity is released
        // on dequeue, so the producer can unblock it without draining the FIFO.
        last_gate.wait();
    });
    const size_t held_pending{runner.size()};
    release_first.set_value();
    const bool capacity_released{runner.waitForPendingAtMost(0)};
    release_last.set_value();
    runner.stop();

    // Shutdown can still enqueue final chainstate notifications. The caller
    // drains them after the worker has stopped, including nested notifications.
    runner.insert([&] {
        draining_id = std::this_thread::get_id();
        order.push_back(3);
        runner.insert([&] { order.push_back(5); });
    });
    runner.insert([&] { order.push_back(4); });
    BOOST_CHECK_EQUAL(runner.size(), 2U);
    runner.flush();
    const std::vector<int> expected{1, 2, 3, 4, 5};
    BOOST_CHECK_EQUAL(held_pending, 1U);
    BOOST_CHECK(capacity_released);
    BOOST_CHECK(worker_id != std::this_thread::get_id());
    BOOST_CHECK(draining_id == std::this_thread::get_id());
    BOOST_CHECK_EQUAL_COLLECTIONS(order.begin(), order.end(), expected.begin(), expected.end());
    BOOST_CHECK_EQUAL(runner.size(), 0U);
}
#endif

#if defined(__APPLE__) && defined(__x86_64__)
BOOST_AUTO_TEST_CASE(validation_semaphore_idle_bursts_and_reentrant_fifo)
{
    ValidationTaskRunner runner;
    const bool initially_sleeping{ValidationSemaphoreTestAccess::WaitForSleeping(runner)};
    std::vector<int> order;
    bool callback_outside_mutex{false};
    std::promise<void> started, release_first, drained, second_done;
    auto entered{started.get_future()};
    auto release{release_first.get_future()};
    auto done{drained.get_future()};
    auto second{second_done.get_future()};
    runner.insert([&] {
        callback_outside_mutex = ValidationSemaphoreTestAccess::QueueMutexAvailable(runner);
        order.push_back(0);
        started.set_value();
        release.wait();
        if (callback_outside_mutex) {
            runner.insert([&] { order.push_back(32); drained.set_value(); });
        }
    });
    const auto entered_status{entered.wait_for(5s)};
    for (int i{1}; i < 32; ++i) runner.insert([&, i] { order.push_back(i); });
    release_first.set_value();
    const auto done_status{done.wait_for(5s)};
    const bool sleeping_again{ValidationSemaphoreTestAccess::WaitForSleeping(runner)};
    runner.insert([&] { order.push_back(33); second_done.set_value(); });
    const auto second_status{second.wait_for(5s)};
    runner.stop();
    runner.flush();
    std::vector<int> expected;
    for (int i{0}; i < 34; ++i) expected.push_back(i);
    BOOST_CHECK(initially_sleeping);
    BOOST_CHECK(entered_status == std::future_status::ready);
    BOOST_CHECK(callback_outside_mutex);
    BOOST_CHECK(done_status == std::future_status::ready);
    BOOST_CHECK(sleeping_again);
    BOOST_CHECK(second_status == std::future_status::ready);
    BOOST_CHECK(order == expected);
    BOOST_CHECK_EQUAL(runner.size(), 0U);
}

BOOST_AUTO_TEST_CASE(validation_semaphore_multiproducer_backpressure)
{
    ValidationTaskRunner runner;
    std::promise<void> blocked, release_first;
    auto entered{blocked.get_future()};
    auto release{release_first.get_future()};
    runner.insert([&] { blocked.set_value(); release.wait(); });
    const auto entered_status{entered.wait_for(5s)};
    std::array<std::vector<int>, 2> orders;
    std::array<std::promise<void>, 2> produced;
    auto first_done{produced[0].get_future()};
    auto second_done{produced[1].get_future()};
    auto produce = [&](size_t producer) {
        for (int i{0}; i < 24; ++i) {
            runner.insert([&, producer, i] { orders[producer].push_back(i); });
            runner.waitForPendingAtMost(10);
        }
        produced[producer].set_value();
    };
    std::thread first{produce, 0};
    std::thread second{produce, 1};
    const bool capacity_waiters{ValidationSemaphoreTestAccess::WaitForCapacityWaiters(runner, 2)};
    release_first.set_value();
    const auto first_status{first_done.wait_for(5s)};
    const auto second_status{second_done.wait_for(5s)};
    // Stop also releases capacity predicates on a failure path, before joins.
    runner.stop();
    first.join();
    second.join();
    runner.flush();
    std::vector<int> expected;
    for (int i{0}; i < 24; ++i) expected.push_back(i);
    BOOST_CHECK(entered_status == std::future_status::ready);
    BOOST_CHECK(capacity_waiters);
    BOOST_CHECK(first_status == std::future_status::ready);
    BOOST_CHECK(second_status == std::future_status::ready);
    BOOST_CHECK(orders[0] == expected);
    BOOST_CHECK(orders[1] == expected);
    BOOST_CHECK_EQUAL(runner.size(), 0U);
}

BOOST_AUTO_TEST_CASE(validation_semaphore_idle_stop_and_flush)
{
    for (int iteration{0}; iteration < 8; ++iteration) {
        ValidationTaskRunner runner;
        const bool sleeping{ValidationSemaphoreTestAccess::WaitForSleeping(runner)};
        runner.stop();
        runner.stop();
        runner.stop();
        std::vector<int> order;
        runner.insert([&] { order.push_back(1); runner.insert([&] { order.push_back(3); }); });
        runner.insert([&] { order.push_back(2); });
        BOOST_CHECK_EQUAL(runner.size(), 2U);
        runner.flush();
        const std::vector<int> expected{1, 2, 3};
        BOOST_CHECK(sleeping);
        BOOST_CHECK(order == expected);
        BOOST_CHECK_EQUAL(runner.size(), 0U);
    }
}

BOOST_AUTO_TEST_CASE(validation_semaphore_flush_exception_and_target_lifetime)
{
    ValidationTaskRunner runner;
    runner.stop();
    std::vector<int> order;
    bool execution_outside{false};
    bool destruction_outside{false};
    struct Target {
        ValidationTaskRunner& runner;
        std::vector<int>& order;
        bool& execution_outside;
        bool& destruction_outside;
        Target(ValidationTaskRunner& r, std::vector<int>& o, bool& e, bool& d)
            : runner{r}, order{o}, execution_outside{e}, destruction_outside{d} {}
        void operator()()
        {
            execution_outside = ValidationSemaphoreTestAccess::QueueMutexAvailable(runner);
            order.push_back(1);
            throw std::runtime_error{"validation flush"};
        }
        ~Target()
        {
            destruction_outside = ValidationSemaphoreTestAccess::QueueMutexAvailable(runner);
            if (destruction_outside) runner.insert([&order = order] { order.push_back(3); });
        }
    };
    auto target{std::make_shared<Target>(runner, order, execution_outside, destruction_outside)};
    runner.insert([target] { (*target)(); });
    target.reset();
    runner.insert([&] { order.push_back(2); });
    BOOST_CHECK_THROW(runner.flush(), std::runtime_error);
    BOOST_CHECK(execution_outside);
    BOOST_CHECK(destruction_outside);
    BOOST_CHECK_EQUAL(runner.size(), 2U);
    BOOST_CHECK_NO_THROW(runner.flush());
    const std::vector<int> expected{1, 2, 3};
    BOOST_CHECK(order == expected);
    BOOST_CHECK_EQUAL(runner.size(), 0U);
}
#endif

BOOST_AUTO_TEST_CASE(serial_callbacks_resume_after_exception_and_stop)
{
    CScheduler scheduler;
    SerialTaskRunner runner{scheduler};
    std::vector<int> order;
    runner.insert([&] { order.push_back(1); });
    runner.insert([&] {
        order.push_back(2);
        throw std::runtime_error{"validation callback"};
    });
    runner.insert([&] {
        order.push_back(3);
        scheduler.stop();
    });
    runner.insert([&] { order.push_back(4); });

    BOOST_CHECK_THROW(scheduler.serviceQueue(), std::runtime_error);
    BOOST_CHECK_EQUAL(order.size(), 2U);
    scheduler.serviceQueue();
    BOOST_CHECK_EQUAL(runner.size(), 1U);
    runner.flush();

    const std::vector<int> expected{1, 2, 3, 4};
    BOOST_CHECK_EQUAL_COLLECTIONS(order.begin(), order.end(), expected.begin(), expected.end());
}

#if (defined(__APPLE__) && defined(__x86_64__)) || \
    (defined(WIN32) && defined(__MINGW32__) && defined(_UCRT) && (defined(__x86_64__) || defined(_M_X64)))
BOOST_AUTO_TEST_CASE(serial_callbacks_yield_to_ready_scheduler_tasks)
{
    constexpr int queued_callbacks{32};
    CScheduler scheduler;
    SerialTaskRunner runner{scheduler};
    std::vector<int> order;
    size_t callbacks_before_other_task{queued_callbacks};
    std::promise<void> first_started, release_first, drained;
    auto first_ready{first_started.get_future()};
    auto gate{release_first.get_future()};
    auto finished{drained.get_future()};

    runner.insert([&] {
        first_started.set_value();
        gate.wait();
    });
    for (int i{1}; i <= queued_callbacks; ++i) {
        runner.insert([&, i] {
            order.push_back(i);
            if (i == queued_callbacks) drained.set_value();
        });
    }
    std::thread worker{[&] { scheduler.serviceQueue(); }};
    const auto wake_status{first_ready.wait_for(5s)};
    scheduler.scheduleFromNow([&] { callbacks_before_other_task = order.size(); }, 0ms);
    // Expire the callback turn while its first callback is held. Increasing the
    // burst limit must not postpone an already ready task past this deadline.
    std::this_thread::sleep_for(2ms);
    release_first.set_value();
    const auto drain_status{finished.wait_for(5s)};
    scheduler.stop();
    worker.join();
    runner.flush();

    BOOST_CHECK(wake_status == std::future_status::ready);
    BOOST_CHECK(drain_status == std::future_status::ready);
    BOOST_CHECK_EQUAL(callbacks_before_other_task, 0U);
    BOOST_REQUIRE_EQUAL(order.size(), queued_callbacks);
    for (size_t i{0}; i < order.size(); ++i) BOOST_CHECK_EQUAL(order[i], i + 1);
}

BOOST_AUTO_TEST_CASE(serial_callbacks_stop_before_next_callback)
{
    CScheduler scheduler;
    SerialTaskRunner runner{scheduler};
    std::vector<int> order;
    std::promise<void> first_started, release_first;
    auto first_ready{first_started.get_future()};
    auto gate{release_first.get_future()};
    runner.insert([&] {
        order.push_back(1);
        first_started.set_value();
        gate.wait();
    });
    for (int i{2}; i <= 5; ++i) runner.insert([&, i] { order.push_back(i); });
    std::thread worker{[&] { scheduler.serviceQueue(); }};
    const auto wake_status{first_ready.wait_for(5s)};
    // A stop during a callback must leave later callbacks for explicit draining.
    scheduler.stop();
    release_first.set_value();
    worker.join();
    const size_t stopped_count{order.size()};
    const size_t pending_count{runner.size()};
    runner.flush();

    BOOST_CHECK(wake_status == std::future_status::ready);
    BOOST_CHECK_EQUAL(stopped_count, 1U);
    BOOST_CHECK_EQUAL(pending_count, 4U);
    const std::vector<int> expected{1, 2, 3, 4, 5};
    BOOST_CHECK_EQUAL_COLLECTIONS(order.begin(), order.end(), expected.begin(), expected.end());
}

BOOST_AUTO_TEST_CASE(serial_callbacks_wake_append_and_drain)
{
    constexpr int queued_callbacks{1024};
    constexpr int last_callback{queued_callbacks + 2};
    CScheduler scheduler;
    SerialTaskRunner runner{scheduler};
    std::vector<int> order;
    std::promise<void> scheduler_started, first_started, release_first, drained;
    auto first_ready{first_started.get_future()};
    auto gate{release_first.get_future()};
    auto finished{drained.get_future()};

    // Start servicing before the first callback is inserted, so insertion must
    // wake an idle scheduler rather than rely on an already reserved turn.
    scheduler.scheduleFromNow([&] { scheduler_started.set_value(); }, 0ms);
    std::thread worker{[&] { scheduler.serviceQueue(); }};
    scheduler_started.get_future().wait();
    runner.insert([&] {
        order.push_back(1);
        first_started.set_value();
        gate.wait();
        // A callback can append more work without deadlocking or overtaking
        // callbacks inserted while it was running.
        runner.insert([&] {
            order.push_back(last_callback);
            drained.set_value();
        });
    });
    const auto wake_status{first_ready.wait_for(5s)};
    for (int i{2}; i < last_callback; ++i) {
        runner.insert([&, i] { order.push_back(i); });
    }
    const size_t held_pending{runner.size()};
    release_first.set_value();
    const auto drain_status{finished.wait_for(5s)};
    scheduler.stop();
    worker.join();
    // Drain on failure too, so no callback outlives the test's captured state.
    runner.flush();

    BOOST_CHECK(wake_status == std::future_status::ready);
    BOOST_CHECK(drain_status == std::future_status::ready);
    BOOST_CHECK_EQUAL(held_pending, queued_callbacks);
    BOOST_REQUIRE_EQUAL(order.size(), last_callback);
    for (size_t i{0}; i < order.size(); ++i) BOOST_CHECK_EQUAL(order[i], i + 1);

    // Final notifications may arrive after scheduler shutdown. They must stay
    // queued and be drained in FIFO order, including reentrant insertion.
    const auto caller{std::this_thread::get_id()};
    std::thread::id draining_thread;
    runner.insert([&] {
        draining_thread = std::this_thread::get_id();
        order.push_back(last_callback + 1);
        runner.insert([&] { order.push_back(last_callback + 3); });
    });
    runner.insert([&] { order.push_back(last_callback + 2); });
    BOOST_CHECK_EQUAL(runner.size(), 2U);
    runner.flush();
    BOOST_CHECK(draining_thread == caller);
    BOOST_CHECK_EQUAL(runner.size(), 0U);
    const std::vector<int> expected{last_callback + 1, last_callback + 2, last_callback + 3};
    BOOST_CHECK_EQUAL_COLLECTIONS(order.end() - 3, order.end(), expected.begin(), expected.end());
}

BOOST_AUTO_TEST_CASE(serial_callbacks_destroy_heap_target_outside_queue_lock)
{
    struct NotifyOnDestruction {
        CScheduler& scheduler;
        SerialTaskRunner& runner;
        std::vector<int>& order;

        ~NotifyOnDestruction()
        {
            runner.insert([schedule = &scheduler, observed = &order] {
                observed->push_back(3);
                schedule->stop();
            });
        }
    };

    for (const bool raise : {false, true}) {
        CScheduler scheduler;
        std::vector<int> order;
        SerialTaskRunner runner{scheduler};
        auto target{std::make_shared<NotifyOnDestruction>(scheduler, runner, order)};
        const std::array<int, 64> padding{};
        runner.insert([owner = std::move(target), padding, &order, raise] {
            BOOST_REQUIRE(owner);
            BOOST_CHECK_EQUAL(padding.front(), 0);
            order.push_back(1);
            if (raise) throw std::runtime_error{"validation callback"};
        });
        runner.insert([&] { order.push_back(2); });

        if (raise) {
            BOOST_CHECK_THROW(scheduler.serviceQueue(), std::runtime_error);
        }
        BOOST_CHECK_NO_THROW(scheduler.serviceQueue());
        runner.flush();
        const std::vector<int> expected{1, 2, 3};
        BOOST_CHECK_EQUAL_COLLECTIONS(order.begin(), order.end(), expected.begin(), expected.end());
        BOOST_CHECK_EQUAL(runner.size(), 0U);
    }
}
#endif

BOOST_AUTO_TEST_CASE(mockforward)
{
    CScheduler scheduler;

    int counter{0};
    CScheduler::Function dummy = [&counter]{counter++;};

    // schedule jobs for 2, 5 & 8 minutes into the future

    scheduler.scheduleFromNow(dummy, std::chrono::minutes{2});
    scheduler.scheduleFromNow(dummy, std::chrono::minutes{5});
    scheduler.scheduleFromNow(dummy, std::chrono::minutes{8});

    // check taskQueue
    std::chrono::steady_clock::time_point first, last;
    size_t num_tasks = scheduler.getQueueInfo(first, last);
    BOOST_CHECK_EQUAL(num_tasks, 3ul);

    std::thread scheduler_thread([&]() { scheduler.serviceQueue(); });

    // bump the scheduler forward 5 minutes
    scheduler.MockForward(std::chrono::minutes{5});

    // ensure scheduler has chance to process all tasks queued for before 1 ms from now.
    scheduler.scheduleFromNow([&scheduler] { scheduler.stop(); }, std::chrono::milliseconds{1});
    scheduler_thread.join();

    // check that the queue only has one job remaining
    num_tasks = scheduler.getQueueInfo(first, last);
    BOOST_CHECK_EQUAL(num_tasks, 1ul);

    // check that the dummy function actually ran
    BOOST_CHECK_EQUAL(counter, 2);

    // check that the time of the remaining job has been updated
    auto now = std::chrono::steady_clock::now();
    int delta = std::chrono::duration_cast<std::chrono::seconds>(first - now).count();
    // should be between 2 & 3 minutes from now
    BOOST_CHECK(delta > 2*60 && delta < 3*60);
}

BOOST_AUTO_TEST_SUITE_END()
