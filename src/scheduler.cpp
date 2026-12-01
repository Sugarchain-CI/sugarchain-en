// Copyright (c) 2015-present The Bitcoin Core developers
// Distributed under the MIT software license, see the accompanying
// file COPYING or http://www.opensource.org/licenses/mit-license.php.

#include <scheduler.h>

#include <sync.h>
#include <util/time.h>

#include <algorithm>
#include <cassert>
#include <functional>
#if defined(__APPLE__) && defined(__x86_64__)
#include <immintrin.h>
#include <util/threadnames.h>
#endif
#include <utility>

#if defined(__APPLE__) && defined(__x86_64__)
CScheduler::CScheduler(std::chrono::microseconds idle_spin_budget) : m_idle_spin_budget{idle_spin_budget}
{
    assert(idle_spin_budget >= std::chrono::microseconds{0});
}
#else
CScheduler::CScheduler() = default;
#endif

CScheduler::~CScheduler()
{
    assert(nThreadsServicingQueue == 0);
    if (stopWhenEmpty) assert(taskQueue.empty());
}


void CScheduler::serviceQueue()
{
    WAIT_LOCK(newTaskMutex, lock);
    ++nThreadsServicingQueue;
#if defined(__APPLE__) && defined(__x86_64__)
    bool waiting{false};
    bool spinning{false};
    bool spin_armed{false};
    std::chrono::steady_clock::time_point spin_deadline;
#endif

    // newTaskMutex is locked throughout this loop EXCEPT
    // when the thread is waiting or when the user's function
    // is called.
    while (!shouldStop()) {
        try {
#if defined(__APPLE__) && defined(__x86_64__)
            if (spin_armed) {
                const auto now{std::chrono::steady_clock::now()};
                if (taskQueue.empty() || taskQueue.begin()->first > now) {
                    // Consume this opportunity once. A revision change or budget
                    // expiry cannot rearm it without another completed callback.
                    spin_armed = false;
                    const auto deadline{taskQueue.empty() ? spin_deadline : std::min(spin_deadline, taskQueue.begin()->first)};
                    if (now < deadline) {
                        const auto revision{m_queue_revision.load(std::memory_order_acquire)};
                        ++m_spinning_threads;
                        spinning = true;
                        {
                            // Producers never wait on a spinner. The queue and
                            // stop predicates are rechecked under this mutex
                            // below before entering either blocking wait.
                            REVERSE_LOCK(lock, newTaskMutex);
                            while (m_queue_revision.load(std::memory_order_acquire) == revision &&
                                   std::chrono::steady_clock::now() < deadline) {
                                _mm_pause();
                            }
                        }
                        --m_spinning_threads;
                        spinning = false;
                    }
                }
            }
#endif
            while (!shouldStop() && taskQueue.empty()) {
                // Wait until there is something to do.
#if defined(__APPLE__) && defined(__x86_64__)
                ++m_waiting_threads;
                waiting = true;
#endif
                newTaskScheduled.wait(lock);
#if defined(__APPLE__) && defined(__x86_64__)
                --m_waiting_threads;
                waiting = false;
#endif
            }

            // Wait until either there is a new task, or until
            // the time of the first item on the queue:

            while (!shouldStop() && !taskQueue.empty()) {
                std::chrono::steady_clock::time_point timeToWaitFor = taskQueue.begin()->first;
#if defined(WIN32) || (defined(__APPLE__) && defined(__x86_64__))
                // Avoid timed-wait overhead for tasks whose deadline has passed.
                // MinGW can also wait an entire Windows timer tick in this case.
                if (timeToWaitFor <= std::chrono::steady_clock::now()) break;
#endif
#if defined(__APPLE__) && defined(__x86_64__)
                ++m_waiting_threads;
                waiting = true;
#endif
                const auto status{newTaskScheduled.wait_until(lock, timeToWaitFor)};
#if defined(__APPLE__) && defined(__x86_64__)
                --m_waiting_threads;
                waiting = false;
#endif
                if (status == std::cv_status::timeout) {
                    break; // Exit loop after timeout, it means we reached the time of the event
                }
            }

            // If there are multiple threads, the queue can empty while we're waiting (another
            // thread may service the task we were waiting on).
            if (shouldStop() || taskQueue.empty())
                continue;

            Function f = taskQueue.begin()->second;
            taskQueue.erase(taskQueue.begin());

            {
                // Unlock before calling f, so it can reschedule itself or another task
                // without deadlocking:
                REVERSE_LOCK(lock, newTaskMutex);
                f();
            }
#if defined(__APPLE__) && defined(__x86_64__)
            if (m_idle_spin_budget > std::chrono::microseconds{0}) {
                spin_deadline = std::chrono::steady_clock::now() + m_idle_spin_budget;
                spin_armed = true;
            }
#endif
        } catch (...) {
#if defined(__APPLE__) && defined(__x86_64__)
            if (waiting) --m_waiting_threads;
            if (spinning) --m_spinning_threads;
#endif
            --nThreadsServicingQueue;
            throw;
        }
    }
    --nThreadsServicingQueue;
    newTaskScheduled.notify_one();
}

void CScheduler::schedule(CScheduler::Function f, std::chrono::steady_clock::time_point t)
{
#if defined(__APPLE__) && defined(__x86_64__)
    bool wake;
#endif
    {
        LOCK(newTaskMutex);
        taskQueue.insert(std::make_pair(t, f));
#if defined(__APPLE__) && defined(__x86_64__)
        m_queue_revision.store(m_queue_revision.load(std::memory_order_relaxed) + 1, std::memory_order_release);
        // A running worker will inspect this queue before waiting. Notify only
        // workers that are already waiting, using the same lock as the queue.
        // A spinner must not suppress a different worker's notification.
        wake = m_waiting_threads != 0;
#endif
    }
#if defined(__APPLE__) && defined(__x86_64__)
    if (wake) newTaskScheduled.notify_one();
#else
    newTaskScheduled.notify_one();
#endif
}

void CScheduler::MockForward(std::chrono::seconds delta_seconds)
{
    assert(delta_seconds > 0s && delta_seconds <= 1h);

    {
        LOCK(newTaskMutex);

        // use temp_queue to maintain updated schedule
        std::multimap<std::chrono::steady_clock::time_point, Function> temp_queue;

        for (const auto& element : taskQueue) {
            temp_queue.emplace_hint(temp_queue.cend(), element.first - delta_seconds, element.second);
        }

        // point taskQueue to temp_queue
        taskQueue = std::move(temp_queue);
#if defined(__APPLE__) && defined(__x86_64__)
        m_queue_revision.store(m_queue_revision.load(std::memory_order_relaxed) + 1, std::memory_order_release);
#endif
    }

    // notify that the taskQueue needs to be processed
    newTaskScheduled.notify_one();
}

static void Repeat(CScheduler& s, CScheduler::Function f, std::chrono::milliseconds delta)
{
    f();
    s.scheduleFromNow([=, &s] { Repeat(s, f, delta); }, delta);
}

void CScheduler::scheduleEvery(CScheduler::Function f, std::chrono::milliseconds delta)
{
    scheduleFromNow([this, f, delta] { Repeat(*this, f, delta); }, delta);
}

size_t CScheduler::getQueueInfo(std::chrono::steady_clock::time_point& first,
                                std::chrono::steady_clock::time_point& last) const
{
    LOCK(newTaskMutex);
    size_t result = taskQueue.size();
    if (!taskQueue.empty()) {
        first = taskQueue.begin()->first;
        last = taskQueue.rbegin()->first;
    }
    return result;
}

bool CScheduler::AreThreadsServicingQueue() const
{
    LOCK(newTaskMutex);
    return nThreadsServicingQueue;
}


void SerialTaskRunner::MaybeScheduleProcessQueue()
{
    {
        LOCK(m_callbacks_mutex);
        if (m_are_callbacks_running) return;
        if (m_callbacks_pending.empty()) return;
#if defined(__APPLE__) || (defined(WIN32) && defined(__MINGW32__) && defined(_UCRT) && (defined(__x86_64__) || defined(_M_X64)))
        if (m_process_queue_scheduled) return;
        m_process_queue_scheduled = true;
#endif
    }
#if defined(__APPLE__) && defined(__x86_64__)
    ScheduleProcessQueue();
#else
#if defined(__APPLE__) || (defined(WIN32) && defined(__MINGW32__) && defined(_UCRT) && (defined(__x86_64__) || defined(_M_X64)))
    try {
#endif
        m_scheduler.schedule([this] { this->ProcessQueue(); }, std::chrono::steady_clock::now());
#if defined(__APPLE__) || (defined(WIN32) && defined(__MINGW32__) && defined(_UCRT) && (defined(__x86_64__) || defined(_M_X64)))
    } catch (...) {
        LOCK(m_callbacks_mutex);
        m_process_queue_scheduled = false;
        throw;
    }
#endif
#endif
}

#if defined(__APPLE__) && defined(__x86_64__)
void SerialTaskRunner::ScheduleProcessQueue()
{
    try {
        m_scheduler.schedule([this] { this->ProcessQueue(); }, std::chrono::steady_clock::now());
    } catch (...) {
        LOCK(m_callbacks_mutex);
        m_process_queue_scheduled = false;
        throw;
    }
}
#endif

#ifdef __APPLE__
std::function<void()> SerialTaskRunner::PopCallback()
{
    AssertLockHeld(m_callbacks_mutex);
    auto callback{std::move(m_callbacks_pending.front())};
    m_callbacks_pending.pop_front();
    if (m_capacity_waiters && m_callbacks_pending.size() <= m_capacity_wait_limit) {
        m_capacity.notify_all();
    }
    return callback;
}
#endif

void SerialTaskRunner::ProcessQueue()
{
    std::function<void()> callback;
    {
        LOCK(m_callbacks_mutex);
#if defined(__APPLE__) || (defined(WIN32) && defined(__MINGW32__) && defined(_UCRT) && (defined(__x86_64__) || defined(_M_X64)))
        m_process_queue_scheduled = false;
#endif
        if (m_are_callbacks_running) return;
        if (m_callbacks_pending.empty()) return;
        m_are_callbacks_running = true;

#ifdef __APPLE__
        callback = PopCallback();
#else
        callback = std::move(m_callbacks_pending.front());
        m_callbacks_pending.pop_front();
#endif
    }

    // RAII the setting of fCallbacksRunning and calling MaybeScheduleProcessQueue
    // to ensure both happen safely even if callback() throws.
    struct RAIICallbacksRunning {
        SerialTaskRunner* instance;
        explicit RAIICallbacksRunning(SerialTaskRunner* _instance) : instance(_instance) {}
        ~RAIICallbacksRunning()
        {
            {
                LOCK(instance->m_callbacks_mutex);
                instance->m_are_callbacks_running = false;
            }
            instance->MaybeScheduleProcessQueue();
        }
    } raiicallbacksrunning(this);

#if (defined(__APPLE__) && defined(__x86_64__)) || \
    (defined(WIN32) && defined(__MINGW32__) && defined(_UCRT) && (defined(__x86_64__) || defined(_M_X64)))
    const auto deadline{std::chrono::steady_clock::now() + 1ms};
#endif
    callback();
#if (defined(__APPLE__) && defined(__x86_64__)) || \
    (defined(WIN32) && defined(__MINGW32__) && defined(_UCRT) && (defined(__x86_64__) || defined(_M_X64)))
    callback = {};
    // Amortize short callback bursts while preserving the deadline for other tasks.
    for (size_t processed{1}; processed < 16; ++processed) {
        if (std::chrono::steady_clock::now() >= deadline || m_scheduler.StopRequested()) break;
        std::function<void()> next;
        {
            LOCK(m_callbacks_mutex);
            if (m_callbacks_pending.empty()) break;
#ifdef __APPLE__
            next = PopCallback();
#else
            next = std::move(m_callbacks_pending.front());
            m_callbacks_pending.pop_front();
#endif
        }
        next();
    }
#endif
}

void SerialTaskRunner::insert(std::function<void()> func)
{
    {
        LOCK(m_callbacks_mutex);
        m_callbacks_pending.emplace_back(std::move(func));
#if defined(__APPLE__) && defined(__x86_64__)
        // Enqueue and reserve the scheduler turn in one critical section.
        // The running consumer or the reserved turn will observe this callback.
        if (m_are_callbacks_running || m_process_queue_scheduled) return;
        m_process_queue_scheduled = true;
#endif
    }
#if defined(__APPLE__) && defined(__x86_64__)
    ScheduleProcessQueue();
#else
    MaybeScheduleProcessQueue();
#endif
}

void SerialTaskRunner::flush()
{
    assert(!m_scheduler.AreThreadsServicingQueue());
    bool should_continue = true;
    while (should_continue) {
        ProcessQueue();
        LOCK(m_callbacks_mutex);
        should_continue = !m_callbacks_pending.empty();
    }
}

size_t SerialTaskRunner::size()
{
    LOCK(m_callbacks_mutex);
    return m_callbacks_pending.size();
}

#ifdef __APPLE__
bool SerialTaskRunner::waitForPendingAtMost(size_t limit)
{
    WAIT_LOCK(m_callbacks_mutex, lock);
    if (m_callbacks_pending.size() <= limit) return true;

    ++m_capacity_waiters;
    m_capacity_wait_limit = std::max(m_capacity_wait_limit, limit);
    m_capacity.wait(lock, [this, limit]() EXCLUSIVE_LOCKS_REQUIRED(m_callbacks_mutex) {
        return m_callbacks_pending.size() <= limit;
    });
    if (--m_capacity_waiters == 0) m_capacity_wait_limit = 0;
    return true;
}
#endif

#if defined(__APPLE__) && (defined(__aarch64__) || defined(__x86_64__))
#if defined(__APPLE__) && defined(__x86_64__)
ValidationTaskRunner::ValidationTaskRunner() : m_worker{[this] {
    util::ThreadSetInternalName("validation");
    Run(/*drain=*/false);
}} {}
#else
ValidationTaskRunner::ValidationTaskRunner() : m_worker{[this] { Run(/*drain=*/false); }} {}
#endif

ValidationTaskRunner::~ValidationTaskRunner()
{
    stop();
}

void ValidationTaskRunner::Run(bool drain)
{
    WAIT_LOCK(m_mutex, lock);
    while (drain || !m_stopped) {
        if (m_pending.empty()) {
            if (drain) return;
#if defined(__APPLE__) && defined(__x86_64__)
            m_sleeping = true;
            {
                // A producer can release before acquire starts: the permit
                // persists, without requiring it to resume a deferred notify.
                REVERSE_LOCK(lock, m_mutex);
                m_available.acquire();
            }
            m_sleeping = false;
#else
            m_available.wait(lock);
#endif
            continue;
        }

#if defined(__APPLE__) && defined(__x86_64__)
        std::function<void()> callback;
        callback.swap(m_pending.front());
#else
        auto callback{std::move(m_pending.front())};
#endif
        m_pending.pop_front();
        if (m_capacity_waiters != 0 && m_pending.size() <= m_capacity_wait_limit) {
            m_capacity.notify_all();
        }
        {
            REVERSE_LOCK(lock, m_mutex);
#if defined(__APPLE__) && defined(__x86_64__)
            // A moved-from std::function can retain its target. Exchange with
            // an empty wrapper so the final owner is destroyed before relock.
            std::function<void()> task;
            task.swap(callback);
#else
            auto task{std::move(callback)};
#endif
            task();
        }
    }
}

void ValidationTaskRunner::insert(std::function<void()> func)
{
#if defined(__APPLE__) && defined(__x86_64__)
    LOCK(m_mutex);
    m_pending.emplace_back(std::move(func));
    if (!m_stopped && m_sleeping) {
        m_sleeping = false;
        // Actual release stays inside the predicate lock. Later producers
        // cannot depend on a preempted producer completing a promised wake.
        m_available.release();
    }
#else
    bool wake;
    {
        LOCK(m_mutex);
        wake = m_pending.empty() && !m_stopped;
        m_pending.emplace_back(std::move(func));
    }
    if (wake) m_available.notify_one();
#endif
}

void ValidationTaskRunner::stop()
{
    {
        LOCK(m_mutex);
        m_stopped = true;
#if defined(__APPLE__) && defined(__x86_64__)
        if (m_sleeping) {
            m_sleeping = false;
            m_available.release();
        }
#endif
    }
#if !defined(__APPLE__) || !defined(__x86_64__)
    m_available.notify_one();
#endif
    m_capacity.notify_all();
    if (m_worker.joinable()) m_worker.join();
}

void ValidationTaskRunner::flush()
{
    assert(!m_worker.joinable());
    Run(/*drain=*/true);
}

size_t ValidationTaskRunner::size()
{
    LOCK(m_mutex);
    return m_pending.size();
}

bool ValidationTaskRunner::waitForPendingAtMost(size_t limit)
{
    WAIT_LOCK(m_mutex, lock);
    if (m_stopped || m_pending.size() <= limit) return true;

    ++m_capacity_waiters;
    m_capacity_wait_limit = std::max(m_capacity_wait_limit, limit);
    m_capacity.wait(lock, [this, limit]() EXCLUSIVE_LOCKS_REQUIRED(m_mutex) {
        return m_stopped || m_pending.size() <= limit;
    });
    if (--m_capacity_waiters == 0) m_capacity_wait_limit = 0;
    return true;
}
#endif
