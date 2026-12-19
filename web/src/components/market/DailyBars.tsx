import { History, type Bar } from './History';
export type DailyBar = Bar;
export function DailyBars({bars}:{bars:DailyBar[]}) { return <History daily={bars}/>; }
