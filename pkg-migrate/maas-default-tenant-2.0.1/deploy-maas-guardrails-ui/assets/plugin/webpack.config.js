const path=require('node:path');
const {ConsoleRemotePlugin}=require('@openshift-console/dynamic-plugin-sdk-webpack');
module.exports={
  context:__dirname,entry:{},devtool:false,
  output:{path:path.resolve(__dirname,'dist'),chunkFilename:'[name]-[contenthash].js',clean:true},
  module:{rules:[
    {test:/\.(html|css)$/,type:'asset/source'},
    {test:/\.svg$/,type:'asset/inline'}
  ]},
  plugins:[new ConsoleRemotePlugin()]
};
