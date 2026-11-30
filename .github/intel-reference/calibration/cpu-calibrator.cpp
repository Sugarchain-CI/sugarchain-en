// Fixed diagnostic kernels. No product code, files, network or storage I/O in timed regions.
#include <array>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <thread>
#include <vector>

constexpr uint64_t SEEDS[2]={0x243f6a8885a308d3ULL,0x13198a2e03707344ULL};
constexpr uint64_t KAT[4]={0xab3effe11cb0b5bfULL,0x8371410c902b2a1cULL,0x15797257f9bcff82ULL,0x429fcf61524f5e94ULL};
constexpr uint64_t WORK=1ULL<<25;
constexpr unsigned REPS=5;
volatile uint64_t warmup_sink=0;
uint64_t rol(uint64_t x,unsigned n){return (x<<n)|(x>>(64-n));}
struct alignas(64) State {uint64_t x,y;std::array<uint64_t,8192> table;};
State prepare(uint64_t seed){
 State s{};s.x=seed^0x6a09e667f3bcc909ULL;s.y=seed^0xbb67ae8584caa73bULL;uint64_t z=seed;
 for(auto& v:s.table){z+=0x9e3779b97f4a7c15ULL;uint64_t t=z;t=(t^(t>>30))*0xbf58476d1ce4e5b9ULL;t=(t^(t>>27))*0x94d049bb133111ebULL;v=t^(t>>31);}
 return s;
}
uint64_t consume(State& s,uint64_t n,bool cache){
 uint64_t x=s.x,y=s.y;
 if(cache){
  for(uint64_t i=0;i<n;++i){auto k=(x>>32)&8191;uint64_t v=s.table[k];x=rol(x^v,17)*0xd6e8feb86659fd93ULL+i+1;y=rol(y+x,29)^0xa0761d6478bd642fULL;s.table[k]=v^y;}
 }else{
  for(uint64_t i=0;i<n;++i){x^=rol(y+0x9e3779b97f4a7c15ULL,17);x*=0xd6e8feb86659fd93ULL;y=(y^rol(x,31))*0xa0761d6478bd642fULL+i+1;}
 }
 s.x=x;s.y=y;return x^rol(y,23)^(cache?s.table[(y>>32)&8191]:0);
}
std::string hex(uint64_t x){std::ostringstream o;o<<std::hex<<std::setfill('0')<<std::setw(16)<<x;return o.str();}
bool kat(){for(unsigned k=0;k<2;++k)for(unsigned w=0;w<2;++w){auto s=prepare(SEEDS[w]);if(consume(s,64,k)!=KAT[k*2+w])return false;}return true;}
struct Result {unsigned rep,kind;double seconds;std::array<uint64_t,2> checksums;};
Result trial(unsigned rep,unsigned kind){
 const bool cache=kind==1||kind==3;const bool parallel=kind>=2;
 std::array<State,2> states{prepare(SEEDS[0]^(uint64_t(rep)*0xe7037ed1a0b428dbULL)),prepare(SEEDS[1]^(uint64_t(rep)*0xe7037ed1a0b428dbULL))};
 std::array<uint64_t,2> sums{};std::atomic<unsigned> ready{0};std::atomic<bool> go{false};std::array<std::thread,2> threads;
 if(parallel){for(unsigned w=0;w<2;++w)threads[w]=std::thread([&,w]{ready.fetch_add(1,std::memory_order_release);while(!go.load(std::memory_order_acquire))std::this_thread::yield();sums[w]=consume(states[w],WORK,cache);});while(ready.load(std::memory_order_acquire)!=2)std::this_thread::yield();}
 const auto start=std::chrono::steady_clock::now();
 if(parallel){go.store(true,std::memory_order_release);for(auto& t:threads)t.join();}else{for(unsigned w=0;w<2;++w)sums[w]=consume(states[w],WORK,cache);}
 const auto stop=std::chrono::steady_clock::now();return {rep,kind,std::chrono::duration<double>(stop-start).count(),sums};
}
int main(int argc,char** argv){
 if(!kat()){std::cerr<<"Known-answer failure\n";return 2;}
 if(argc!=2||(std::string(argv[1])!="--kat"&&std::string(argv[1])!="--run")){std::cerr<<"Use --kat or --run; workload is fixed.\n";return 2;}
 if(std::string(argv[1])=="--kat"){std::cout<<"{\"protocol\":\"r14-hwcal-v1\",\"kat\":\"passed\",\"vectors\":[";for(unsigned i=0;i<4;++i)std::cout<<(i?",":"")<<'\"'<<hex(KAT[i])<<'\"';std::cout<<"]}\n";return 0;}
 for(unsigned k=0;k<2;++k)for(unsigned w=0;w<2;++w){auto s=prepare(SEEDS[w]);warmup_sink^=consume(s,4096,k);}
 std::vector<Result> rows;for(unsigned rep=0;rep<REPS;++rep)for(unsigned order=0;order<4;++order)rows.push_back(trial(rep,(order+rep)%4));
 std::cout<<std::setprecision(17)<<"{\"protocol\":\"r14-hwcal-v1\",\"kat\":\"passed\",\"streams\":2,\"iterations_per_stream\":"<<WORK<<",\"repetitions\":"<<REPS<<",\"timed_io\":false,\"results\":[";
 for(unsigned i=0;i<rows.size();++i){const auto& v=rows[i];std::cout<<(i?",":"")<<"{\"trial\":"<<v.rep<<",\"kernel\":\""<<((v.kind==1||v.kind==3)?"cache64k":"scalar")<<"\",\"mode\":\""<<(v.kind>=2?"parallel2":"serial")<<"\",\"seconds\":"<<v.seconds<<",\"checksums\":[\""<<hex(v.checksums[0])<<"\",\""<<hex(v.checksums[1])<<"\"]}";}
 std::cout<<"]}\n";return 0;
}
