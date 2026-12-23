import { ClientsList } from "@/components/clients/ClientsList";
import { RecentsList } from "@/components/clients/RecentsList";

export default function ClientsPage() {
  return (
    <div className="space-y-8">
      <RecentsList />
      <ClientsList />
    </div>
  );
}
