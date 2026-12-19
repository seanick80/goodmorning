import { useQuery } from "@tanstack/react-query";
import { fetchNetwork } from "../api/network";

export function useNetwork() {
  return useQuery({
    queryKey: ["network"],
    queryFn: fetchNetwork,
    refetchInterval: 30 * 1000,
  });
}
