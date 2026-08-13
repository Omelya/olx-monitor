import { Skeleton } from "@/components/ui/skeleton";

/** Каркас сторінки каналів, поки RSC ходить у бекенд. */
export default function ChannelsLoading() {
  return (
    <div className="space-y-6">
      <div className="space-y-2">
        <Skeleton className="h-8 w-44" />
        <Skeleton className="h-4 w-64" />
      </div>
      <Skeleton className="h-44 w-full rounded-xl" />
    </div>
  );
}
