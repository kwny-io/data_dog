"use client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { get, link, post, type Order, type Page } from "@/lib/fleet";
import type { AlertEvent } from "@/lib/api/types";
import { Button } from "./ui/primitives";

export function AlertRepair({
  alert,
  close,
}: {
  alert: AlertEvent;
  close: () => void;
}) {
  const cache = useQueryClient();
  const event_id = alert.event_id;
  const orders = useQuery({
    queryKey: ["fleet", "orders", "", event_id, 0],
    queryFn: () => get<Page<Order>>("/orders", { event_id, limit: 25 }),
    retry: false,
  });
  const add = useMutation({
    mutationFn: () =>
      post("/orders", {
        event_id,
        device_id: alert.device_ref,
        component: alert.component_ref,
        title: "告警维修 · " + alert.component_ref,
        urgent: alert.state === "escalated",
      }),
    onSuccess: () => cache.invalidateQueries({ queryKey: ["fleet"] }),
  });
  if (orders.data?.items.some((o) => o.state !== "closed"))
    return (
      <Link
        className={link}
        href={{ pathname: "/maintenance", query: { event: event_id } }}
      >
        进入关联工单复检 →
      </Link>
    );
  return (
    <div className="flex flex-wrap gap-2">
      <Button disabled={orders.isLoading || add.isPending} onClick={() => add.mutate()}>
        创建维修工单
      </Button>
      <Button disabled={add.isPending} onClick={close}>
        已修复并关闭
      </Button>
      {add.error?.message || orders.error?.message}
    </div>
  );
}
