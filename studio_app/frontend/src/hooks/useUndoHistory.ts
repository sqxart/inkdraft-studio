import { useCallback, useRef, useState } from 'react'

interface HistoryState<T> {
  past: T[]
  present: T
  future: T[]
}

const MAX_HISTORY = 80
const COALESCE_MS = 450

function cloneValue<T>(val: T): T {
  if (typeof structuredClone === 'function') {
    return structuredClone(val)
  }
  return JSON.parse(JSON.stringify(val)) as T
}

export function useUndoHistory<T>(initialValue: T) {
  const [state, setState] = useState<HistoryState<T>>(() => ({
    past: [],
    present: cloneValue(initialValue),
    future: [],
  }))
  const stateRef = useRef(state)
  stateRef.current = state

  const lastCommitAt = useRef(0)
  const lastGroupKey = useRef<string | null>(null)

  const commitState = useCallback((next: HistoryState<T>) => {
    stateRef.current = next
    setState(next)
  }, [])

  const push = useCallback((nextValue: T, options?: { groupKey?: string; immediate?: boolean }) => {
    const prev = stateRef.current
    const nextSnap = cloneValue(nextValue)
    if (JSON.stringify(prev.present) === JSON.stringify(nextSnap)) {
      return
    }
    const now = Date.now()
    const key = options?.groupKey ?? null
    const shouldCoalesce =
      !options?.immediate &&
      key !== null &&
      key === lastGroupKey.current &&
      now - lastCommitAt.current <= COALESCE_MS

    lastCommitAt.current = now
    lastGroupKey.current = key

    if (shouldCoalesce && prev.past.length > 0) {
      commitState({
        past: prev.past,
        present: nextSnap,
        future: [],
      })
      return
    }

    const nextPast = [...prev.past, prev.present]
    if (nextPast.length > MAX_HISTORY) {
      nextPast.splice(0, nextPast.length - MAX_HISTORY)
    }
    commitState({
      past: nextPast,
      present: nextSnap,
      future: [],
    })
  }, [commitState])

  const reset = useCallback((nextValue: T) => {
    lastCommitAt.current = 0
    lastGroupKey.current = null
    commitState({
      past: [],
      present: cloneValue(nextValue),
      future: [],
    })
  }, [commitState])

  const undo = useCallback((): T | null => {
    const prev = stateRef.current
    if (prev.past.length === 0) return null
    lastGroupKey.current = null
    const previous = prev.past[prev.past.length - 1]
    const restored = cloneValue(previous)
    commitState({
      past: prev.past.slice(0, -1),
      present: previous,
      future: [prev.present, ...prev.future].slice(0, MAX_HISTORY),
    })
    return restored
  }, [commitState])

  const redo = useCallback((): T | null => {
    const prev = stateRef.current
    if (prev.future.length === 0) return null
    lastGroupKey.current = null
    const next = prev.future[0]
    const restored = cloneValue(next)
    commitState({
      past: [...prev.past, prev.present].slice(-MAX_HISTORY),
      present: next,
      future: prev.future.slice(1),
    })
    return restored
  }, [commitState])

  return {
    present: state.present,
    canUndo: state.past.length > 0,
    canRedo: state.future.length > 0,
    undoCount: state.past.length,
    redoCount: state.future.length,
    push,
    reset,
    undo,
    redo,
  }
}
