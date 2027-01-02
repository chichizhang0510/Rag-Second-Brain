---
title: Operating Systems Internals
tags: [systems, os]
---

# Operating Systems

## Virtual Memory and Page Tables

Virtual memory gives every process an isolated linear address space decoupled from physical RAM frames. The CPU's Memory Management Unit (MMU) translates virtual page numbers to physical frame numbers via multi-level page tables, accelerated by the Translation Lookaside Buffer (TLB) hardware cache. Accessing an unmapped or swapped-out page triggers a page fault trap into the kernel, which allocates a frame or loads the page from disk.

## Copy-on-Write Fork Optimization

Traditional fork() duplicates a parent process's entire address space, which is wasteful when followed immediately by exec(). Copy-on-Write (CoW) marks shared physical pages as read-only in both parent and child page tables instead of copying memory upfront. Only when either process attempts a write does a protection fault occur, prompting the kernel to allocate and copy just that single 4 KB page.

## I/O Multiplexing: epoll vs select and poll

Both select() and poll() require passing the entire set of watched file descriptors from user space to kernel space on every call and scanning them in O(N) time. Linux's epoll maintains the interest set inside a kernel red-black tree and pushes ready descriptors onto an event queue via hardware/driver callbacks, delivering O(1) readiness notification per active socket for high-concurrency servers.

## Synchronization: Mutexes, Spinlocks, and Deadlocks

A mutex puts a waiting thread to sleep via kernel scheduling, freeing the CPU core when lock hold times are long, whereas a spinlock busy-waits in a tight atomic compare-and-swap loop to avoid context-switch overhead during very short critical sections. Deadlock requires four Coffman conditions simultaneously: mutual exclusion, hold and wait, no preemption, and circular wait; enforcing a global lock acquisition ordering breaks circular wait.
